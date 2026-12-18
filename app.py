import os
import posixpath
import sqlite3
from datetime import datetime
from urllib.parse import quote, urlparse, urlunparse

import requests
from flask import Flask, Response, flash, redirect, render_template, request

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "hdfs-gui-dev")

# ---------------- Settings ----------------
VM_IP = os.environ.get("HDFS_VM_IP", "192.168.150.128")
NAMENODE_PORT = os.environ.get("HDFS_NAMENODE_PORT", "50070")
NAMENODE = f"http://{VM_IP}:{NAMENODE_PORT}"
HDFS_USER = os.environ.get("HDFS_USER", "bigdata")
PREVIEW_BYTES = 4096
DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "history.db")


# ---------------- Small helpers ----------------
def human_size(num_bytes):
    size = float(num_bytes)
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} PB"


app.jinja_env.filters["human"] = human_size


def clean(path):
    """Always return a clean absolute path like /user/bigdata"""
    return posixpath.normpath("/" + (path or "/").lstrip("/"))


def build_breadcrumbs(path):
    crumbs = [{"name": "/", "path": "/"}]
    current = ""
    for part in path.split("/"):
        if part:
            current += "/" + part
            crumbs.append({"name": part, "path": current})
    return crumbs


# ---------------- Command history (SQLite) ----------------
def db():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db()
    conn.execute(
        """CREATE TABLE IF NOT EXISTS history (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               time TEXT, action TEXT, path TEXT,
               command TEXT, ok INTEGER, message TEXT)"""
    )
    conn.commit()
    conn.close()


def log(action, path, command, ok=True, message=""):
    conn = db()
    conn.execute(
        "INSERT INTO history (time, action, path, command, ok, message) VALUES (?,?,?,?,?,?)",
        (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), action, path, command, int(ok), message),
    )
    conn.commit()
    conn.close()


def get_history(limit=15):
    conn = db()
    rows = conn.execute("SELECT * FROM history ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return rows


init_db()


# ---------------- Talking to WebHDFS ----------------
class HdfsError(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind
        self.message = message


HINTS = {
    "FileNotFoundException": "That path does not exist in HDFS.",
    "AccessControlException": f"Permission denied: the HDFS user '{HDFS_USER}' is not allowed to do this here.",
    "FileAlreadyExistsException": "A file with that name already exists in this folder.",
    "SafeModeException": "The NameNode is in safe mode (read-only). Wait, or run: hdfs dfsadmin -safemode leave",
    "PathIsNotEmptyDirectoryException": "The folder is not empty.",
}


def friendly(e):
    if isinstance(e, HdfsError):
        hint = HINTS.get(e.kind)
        return f"{hint} ({e.message})" if hint else f"{e.kind}: {e.message}"
    if isinstance(e, requests.exceptions.RequestException):
        return (
            f"Cannot reach Hadoop at {VM_IP}. Check: is the VM on, is Hadoop running (jps), "
            "and is the firewall off (sudo service iptables stop)?"
        )
    return str(e)


def webhdfs_url(path):
    return f"{NAMENODE}/webhdfs/v1{quote(path)}"


def call(method, path, op, **extra):
    params = {"op": op, "user.name": HDFS_USER}
    params.update(extra)
    return requests.request(
        method, webhdfs_url(path), params=params, allow_redirects=False, timeout=15
    )


def check(resp):
    if resp.status_code >= 400:
        try:
            err = resp.json()["RemoteException"]
        except (ValueError, KeyError):
            raise HdfsError("HttpError", f"HTTP {resp.status_code}")
        raise HdfsError(err.get("exception", "Error"), err.get("message", ""))
    return resp


def fix_location(url):
    """NameNode redirects us to a DataNode using the VM's *name*, which Windows
    can't resolve. Swap the name for the VM's IP address, keep the port."""
    u = urlparse(url)
    netloc = VM_IP + (f":{u.port}" if u.port else "")
    return urlunparse(u._replace(netloc=netloc))


def list_dir(path):
    items = check(call("GET", path, "LISTSTATUS")).json()["FileStatuses"]["FileStatus"]
    rows = []
    for item in items:
        is_dir = item["type"] == "DIRECTORY"
        rows.append({
            "name": item["pathSuffix"],
            "path": posixpath.join(path, item["pathSuffix"]),
            "type": item["type"],
            "size": "-" if is_dir else human_size(item["length"]),
            "owner": item["owner"],
            "permission": item["permission"],
            "replication": item["replication"],
            "modified": datetime.fromtimestamp(item["modificationTime"] / 1000).strftime("%Y-%m-%d %H:%M"),
        })
    rows.sort(key=lambda r: (r["type"] != "DIRECTORY", r["name"].lower()))
    return rows


def folder_summary(path):
    try:
        cs = check(call("GET", path, "GETCONTENTSUMMARY")).json()["ContentSummary"]
        return {"size": human_size(cs["length"]), "files": cs["fileCount"], "dirs": cs["directoryCount"]}
    except Exception:
        return None


def cluster_stats():
    try:
        r = requests.get(
            f"{NAMENODE}/jmx",
            params={"qry": "Hadoop:service=NameNode,name=NameNodeInfo"},
            timeout=10,
        )
        b = r.json()["beans"][0]
        total, used, free = b["Total"], b["Used"], b["Free"]
        return {
            "total": total,
            "used": used,
            "free": free,
            "percent": round(used / total * 100, 2) if total else 0,
            "files": b.get("TotalFiles"),
            "blocks": b.get("TotalBlocks"),
            "safemode": b.get("Safemode") or "Off",
        }
    except Exception:
        return None


def open_stream(path, **extra):
    r = call("GET", path, "OPEN", **extra)
    if r.status_code == 307:
        r = requests.get(fix_location(r.headers["Location"]), stream=True, timeout=30)
    return check(r)


def put_file(path, data):
    r = call("PUT", path, "CREATE", overwrite="false")
    if r.status_code != 307:
        check(r)
        raise HdfsError("UnexpectedReply", f"Expected a redirect, got HTTP {r.status_code}")
    r2 = requests.put(
        fix_location(r.headers["Location"]),
        data=data,
        headers={"Content-Type": "application/octet-stream"},
        timeout=120,
    )
    check(r2)


def preview_file(path):
    status = check(call("GET", path, "GETFILESTATUS")).json()["FileStatus"]
    if status["type"] == "DIRECTORY":
        raise HdfsError("NotAFile", "This is a folder, not a file.")
    raw = open_stream(path, offset=0, length=PREVIEW_BYTES).content
    return {
        "name": posixpath.basename(path),
        "text": raw.decode("utf-8", errors="replace"),
        "truncated": status["length"] > PREVIEW_BYTES,
        "size": human_size(status["length"]),
    }


# ---------------- Pages ----------------
def render_browser(path, preview=None):
    rows, error, summary = [], None, None
    try:
        rows = list_dir(path)
        summary = folder_summary(path)
        log("ls", path, f"hdfs dfs -ls {path}", True)
    except Exception as e:
        error = friendly(e)
        log("ls", path, f"hdfs dfs -ls {path}", False, error)
    return render_template(
        "index.html",
        path=path,
        rows=rows,
        error=error,
        summary=summary,
        crumbs=build_breadcrumbs(path),
        history=get_history(),
        stats=cluster_stats(),
        preview=preview,
    )


@app.route("/")
def home():
    return render_browser(clean(request.args.get("path", "/")))


@app.route("/preview")
def preview():
    file_path = clean(request.args.get("path", "/"))
    parent = posixpath.dirname(file_path) or "/"
    try:
        data = preview_file(file_path)
        log("cat", file_path, f"hdfs dfs -cat {file_path} | head -c {PREVIEW_BYTES}", True)
        return render_browser(parent, preview=data)
    except Exception as e:
        msg = friendly(e)
        log("cat", file_path, f"hdfs dfs -cat {file_path}", False, msg)
        flash(msg, "err")
        return redirect(f"/?path={quote(parent)}")


@app.route("/download")
def download():
    file_path = clean(request.args.get("path", "/"))
    parent = posixpath.dirname(file_path) or "/"
    try:
        r = open_stream(file_path)
        log("get", file_path, f"hdfs dfs -get {file_path} .", True)
        headers = {"Content-Disposition": f'attachment; filename="{posixpath.basename(file_path)}"'}
        if "Content-Length" in r.headers:
            headers["Content-Length"] = r.headers["Content-Length"]
        return Response(r.iter_content(65536), headers=headers)
    except Exception as e:
        msg = friendly(e)
        log("get", file_path, f"hdfs dfs -get {file_path} .", False, msg)
        flash(msg, "err")
        return redirect(f"/?path={quote(parent)}")


@app.route("/upload", methods=["POST"])
def upload():
    parent = clean(request.form.get("parent", "/"))
    f = request.files.get("file")
    if not f or not f.filename:
        flash("Choose a file first.", "err")
        return redirect(f"/?path={quote(parent)}")
    name = posixpath.basename(f.filename.replace("\\", "/"))
    dest = posixpath.join(parent, name)
    cmd = f"hdfs dfs -put {name} {dest}"
    try:
        put_file(dest, f.read())
        log("put", dest, cmd, True)
        flash(f"Uploaded {name}", "ok")
    except Exception as e:
        msg = friendly(e)
        log("put", dest, cmd, False, msg)
        flash(msg, "err")
    return redirect(f"/?path={quote(parent)}")


@app.route("/mkdir", methods=["POST"])
def mkdir():
    parent = clean(request.form.get("parent", "/"))
    name = request.form.get("name", "").strip().strip("/")
    if not name:
        flash("Type a folder name first.", "err")
        return redirect(f"/?path={quote(parent)}")
    dest = posixpath.join(parent, name)
    cmd = f"hdfs dfs -mkdir -p {dest}"
    try:
        check(call("PUT", dest, "MKDIRS"))
        log("mkdir", dest, cmd, True)
        flash(f"Created folder {name}", "ok")
    except Exception as e:
        msg = friendly(e)
        log("mkdir", dest, cmd, False, msg)
        flash(msg, "err")
    return redirect(f"/?path={quote(parent)}")


@app.route("/delete", methods=["POST"])
def delete():
    target = clean(request.form.get("path", "/"))
    parent = clean(request.form.get("parent", "/"))
    cmd = f"hdfs dfs -rm -r {target}"
    try:
        result = check(call("DELETE", target, "DELETE", recursive="true")).json()
        if result.get("boolean"):
            log("rm", target, cmd, True)
            flash(f"Deleted {posixpath.basename(target)}", "ok")
        else:
            raise HdfsError("NotDeleted", "HDFS did not delete it.")
    except Exception as e:
        msg = friendly(e)
        log("rm", target, cmd, False, msg)
        flash(msg, "err")
    return redirect(f"/?path={quote(parent)}")


@app.route("/history/clear", methods=["POST"])
def clear_history():
    conn = db()
    conn.execute("DELETE FROM history")
    conn.commit()
    conn.close()
    return redirect(f"/?path={quote(clean(request.form.get('parent', '/')))}")


if __name__ == "__main__":
    app.run(debug=True)