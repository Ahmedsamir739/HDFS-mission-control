# HDFS Mission Control

A small web app for browsing and managing an **HDFS** cluster from your browser, built with **Flask** and the **WebHDFS REST API**. No Hadoop installation is needed on the machine that runs it.

## Screenshots

### Main page
<img width="1222" height="717" alt="Screenshot 2026-12-18 133425" src="https://github.com/user-attachments/assets/9d55ce4b-1914-445c-995a-73c10b3a5e03" />


The main page. It shows the current path, the upload and "New Folder" controls, and a summary of the folder (total size, number of files and directories).

### Files and folders table
<img width="1026" height="562" alt="Screenshot 2026-12-18 133604" src="https://github.com/user-attachments/assets/51c554c2-e43b-4b20-a6cd-90ebb48eea77" />



Every item shows its size, owner, permissions, replication and modified time. Files have Preview and Download buttons, and everything has a Delete button.

### Uploading a file
<img width="784" height="614" alt="Screenshot 2026-12-18 133623" src="https://github.com/user-attachments/assets/4e533580-60d7-46cc-a7c9-3e683d20cd6f" />



Click Browse to pick a file from your computer, then press "Upload to HDFS" to send it to the current folder.

### Cluster storage
<img width="1025" height="238" alt="Screenshot 2026-12-18 133545" src="https://github.com/user-attachments/assets/d81357ec-c774-4059-aa81-acce6bee6cb8" />


A live view of the cluster's used, free and total space, with a capacity bar.

### Command audit log
<img width="1027" height="265" alt="Screenshot 2026-12-18 133651" src="https://github.com/user-attachments/assets/06f548d6-ab12-49ea-88ea-fd5b1c120432" />


Every action is saved as the equivalent `hdfs dfs` command, with an OK or ERR badge and a re-run button.

<!--
Add each new screenshot as its own block, like this:

### Title of the screenshot
![Short description](snapshots/your-file-name.png)

One or two lines about it.
-->

## Features

- **Browse HDFS**: folders and files, with breadcrumb navigation and details for each item (size, owner, permissions, replication, modified time).
- **Folder summary**: total size, file count and directory count for the current folder.
- **Upload** files to any folder and **download** files back.
- **Create folders** and **delete** files or folders (with a confirmation prompt).
- **File preview**: shows the first 4 KB of a file without downloading it.
- **Cluster dashboard**: storage used / free / total, capacity bar, total files, total blocks and Safe Mode status.
- **Command audit log**: every action is shown as the equivalent `hdfs dfs` command (for example `hdfs dfs -ls /user`), saved in SQLite, with OK/ERR status and a **re-run** link.
- **Friendly errors**: common HDFS errors (path not found, permission denied, Safe Mode, ...) are turned into plain messages, and a clear hint is shown when the cluster cannot be reached.

## How it works

```
Browser  <-->  Flask app (app.py)  <-->  NameNode  (WebHDFS, port 50070)
                     |                       |
                     |                       +--> redirects to a DataNode for file data
                     |
                     +--> SQLite (history.db) for the command log
```

1. The browser talks only to the Flask app.
2. For listing, creating folders, deleting and file info, Flask calls the **NameNode** WebHDFS API (`/webhdfs/v1/<path>?op=...`).
3. For **reading and writing file data**, WebHDFS replies with a redirect to a **DataNode**. The DataNode address in that redirect is usually the VM's hostname, which the host machine often cannot resolve, so the app replaces it with the configured IP and keeps the port.
4. Storage numbers come from the NameNode's `/jmx` endpoint.
5. Each action is saved to a local SQLite database (`history.db`, created automatically) and shown in the audit log.

| Page / route | What it does | HDFS equivalent |
|---|---|---|
| `/` | List a folder | `hdfs dfs -ls` |
| `/preview` | Show the first 4 KB of a file | `hdfs dfs -cat` |
| `/download` | Download a file | `hdfs dfs -get` |
| `/upload` (POST) | Upload a file | `hdfs dfs -put` |
| `/mkdir` (POST) | Create a folder | `hdfs dfs -mkdir -p` |
| `/delete` (POST) | Delete a file or folder | `hdfs dfs -rm -r` |

## Requirements

- Python 3.8+
- A running Hadoop cluster with **WebHDFS enabled** (`dfs.webhdfs.enabled=true`, the default in Hadoop 2.x)
- Network access from your machine to the NameNode **and** DataNode ports (check the firewall)

Tested against Hadoop 2.x running in a VMware VM (NameNode web port `50070`).

## Quick start

```bash
git clone https://github.com/<your-username>/hdfs-mission-control.git
cd hdfs-mission-control
pip install flask requests
python app.py
```

Then open <http://127.0.0.1:5000>.

## Configuration

Settings are read from environment variables. The defaults match the original VM setup.

| Variable | Default | Meaning |
|---|---|---|
| `HDFS_VM_IP` | `192.168.150.128` | IP address of the NameNode / VM |
| `HDFS_NAMENODE_PORT` | `50070` | NameNode WebHDFS port (use `9870` on Hadoop 3.x) |
| `HDFS_USER` | `bigdata` | HDFS user the app acts as |
| `SECRET_KEY` | `hdfs-gui-dev` | Flask secret key (change it if you expose the app) |

Example (Windows PowerShell):

```powershell
$env:HDFS_VM_IP = "192.168.1.50"
$env:HDFS_USER = "hadoop"
python app.py
```

Example (Linux / macOS):

```bash
HDFS_VM_IP=192.168.1.50 HDFS_USER=hadoop python app.py
```

## Project structure

```
hdfs-mission-control/
├── app.py              # Flask app: routes, WebHDFS calls, history log
├── templates/
│   └── index.html      # The whole UI (dark dashboard)
├── snapshots/          # Screenshots used in this README
│   ├── overview.png
│   ├── files-table.png
│   ├── upload.png
│   ├── storage.png
│   └── command-log.png
└── README.md
```

## Troubleshooting

- **"Cannot reach Hadoop"**: check that the VM is on, Hadoop is running (`jps` should list NameNode and DataNode), and the firewall allows the ports (on CentOS 6: `sudo service iptables stop`).
- **Folder listing works but upload/download fails**: the DataNode port is probably blocked, or `HDFS_VM_IP` is wrong.
- **"Permission denied"**: the user in `HDFS_USER` does not have rights on that path.
- **"NameNode is in safe mode"**: wait for it to finish, or run `hdfs dfsadmin -safemode leave` on the cluster.

## Security note

This is a learning / local-development tool. There is **no login**, deletes are **recursive and permanent**, and Flask runs in debug mode. Do not expose it to the internet or an untrusted network.

## Ideas for the future

- Rename / move files
- Search inside the current folder
- Authentication
- Kerberos support
