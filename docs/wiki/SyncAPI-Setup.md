# General
indi-allsky provides a new web service API to synchronize images and videos to a remote indi-allsky [web] server.  indi-allsky is now capable of being its own remote web server instance.

### Note

_The indi-allsky web interface requires the use of a Virtual Private Server [VPS] where you have root access to be able to install packages and services.  A web hosting account, which hosts mainly PHP sites, is not sufficient to support indi-allsky._

## Terms
* `local` - The server connected to the camera
* `remote` - The server receiving the uploaded files

## Distributions
* Ubuntu 26.04
* Ubuntu 24.04
* Ubuntu 22.04
* Debian 13 (Raspberry Pi OS 13)
* Debian 12 (Raspberry Pi OS 12)
* Debian 11 (Raspberry Pi OS 11)


## Install Remote Server

Choose **either** Method 1 (APT package, recommended) **or** Method 2 (manual source install). Both paths produce a web-only `indi-allsky` instance and then proceed to **Generate API Key on Remote Server** below.

### Method 1: APT Package Installation (Recommended)
On your remote VPS or cloud server running Debian or Ubuntu, install `indi-allsky` via the official APT repository (the former `indi-allsky-web` package is now included in the unified `indi-allsky` package):

```bash
# 1. Add GPG Keyring
sudo mkdir -p /etc/apt/keyrings
curl -fsSL https://apt.indi-allsky.org/key.gpg | \
  sudo gpg --dearmor -o /etc/apt/keyrings/indi-allsky.gpg
sudo chmod a+r /etc/apt/keyrings/indi-allsky.gpg

# 2. Add APT Repository Source
sudo tee /etc/apt/sources.list.d/indi-allsky.sources <<EOF
Types: deb
URIs: https://apt.indi-allsky.org
Suites: $(lsb_release -cs)
Components: nightly
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/indi-allsky.gpg
EOF

# 3. Install Package
sudo apt update
sudo apt install -y indi-allsky
```

During installation, answer **Yes** to the **Web-only instance** prompt (Step 1). This skips camera/hardware prompts and disables `indi-allsky.service` and `indiserver.service`, leaving only the web server and `gunicorn-indi-allsky` running.

* **Already installed?** Re-run `sudo dpkg-reconfigure indi-allsky`, decline reusing the existing config, and select **Yes** for **Web-only instance**.
* **Unattended / non-interactive install:** Preseed the debconf selection before `apt install`:
  ```bash
  echo "indi-allsky indi-allsky/web_only_instance boolean true" | sudo debconf-set-selections
  ```

---

### Method 2: Manual Source Installation (`web_only_setup.sh`)
On a vanilla host without the APT package, clone the repository and run `misc/web_only_setup.sh` (do **not** use `setup.sh` for web-only installs):
```bash
sudo apt update && sudo apt install -y git
git clone https://github.com/aaronwmorris/indi-allsky.git
cd indi-allsky
./misc/web_only_setup.sh
```

## Generate API Key on Remote Server

On the remote `indi-allsky` server, provision a dedicated synchronization user account and generate an API key.

The receiver account must be active. Deactivating it also blocks SyncAPI access with its existing key.

### Option 1: Web Administration Interface (Recommended)
1. Navigate to `/indi-allsky/users` on the remote server as an administrative user.
2. Select **Add User**, set username (e.g. `syncuser`), email, and password.
3. Grant **Admin** privileges (required for media creation endpoints).
4. In the user details modal, click **Generate API Key** and copy the generated 64-character token.

---

### Option 2: Command-Line Interface

#### Debian Package (`.deb`) Installations
```bash
# 1. Create synchronization user
sudo indi-allsky-ctl user-add -u syncuser -f "SyncAPI Ingestion" -e "sync@example.local"

# 2. Grant administrative rights
sudo /var/lib/indi-allsky/venv/bin/python /usr/share/indi-allsky/misc/usertool.py setadmin -u syncuser

# 3. Generate API key
sudo /var/lib/indi-allsky/venv/bin/python /usr/share/indi-allsky/misc/usertool.py genapikey -u syncuser
```

#### Source / Git (`setup.sh`) Installations
```bash
source /var/lib/indi-allsky/virtualenv/bin/activate
# Or from git checkout: source virtualenv/indi-allsky/bin/activate

# 1. Create synchronization user
python ./misc/usertool.py adduser -u syncuser -f "SyncAPI Ingestion" -e "sync@example.local"

# 2. Grant administrative rights
python ./misc/usertool.py setadmin -u syncuser

# 3. Generate API key
python ./misc/usertool.py genapikey -u syncuser
```
The utility outputs a 64-character hexadecimal API token:
```text
API key: a1b2c3d4e5f6...
```


## Setup syncapi
Navigate to the config URL in the local server and enable the SyncAPI and add the following details.

* Remote base URL
* Username
* API key

Save and restart

### Synchronization mode
`Live sync` is the default and sends new captures and generated media as they become ready. Choose `Archive sync` for an incremental archive run, started manually or by an optional receiver-availability schedule. See [Archive sync](SyncAPI-Archive) for setup, receiver requirements, speed limits and recovery behaviour.

### Enable multiple upload workers (optional)
You may also enable multiple upload workers so that a single transfer does not halt all upload activities.  More workers requires more memory to support the additional processes.  2GB of memory is recommended for additional workers. These workers handle `Live sync` uploads; an `Archive sync` run uses one archive worker.


## Public Exposure & Reverse Proxy Hardening (Cloudflare Tunnel)
* Keep `INDI_ALLSKY_AUTH_ALL_VIEWS` set to `false` (default) if you want an unauthenticated public gallery while keeping administrative actions protected by Flask-Login.
* **Never** set `LOGIN_DISABLED` to `true` on an internet-exposed server; `LOGIN_DISABLED` disables all authentication checks, allowing anonymous visitors to modify configuration, delete media, or shut down the system.
* To expose a read-only public gallery via Cloudflare Tunnel or a reverse proxy with no login surface, block or gate `/indi-allsky/login`, `/indi-allsky/config`, `/indi-allsky/users`, and `/indi-allsky/admin` at the tunnel/proxy (or protect them with Cloudflare Access), while allowing public gallery paths and `/indi-allsky/sync/v1/*` (which always requires a valid `username` and 64-character `apikey`).


## Timestamps and Timezones
Dates in the indi-allsky database are set to the local time of the local server running capture and are **NOT** UTC and **NOT** timezone aware.  

As of March 2023, for SyncAPI, the timestamps of assets are remapped to the local time of the remote server.  Meaning if a video has a createDate timestamp of 3:05am Pacific Standard Time [PST] and the remote server is set to Eastern Standard Time [EST], the file on the remote server will be 3:05am.

All time calculations for the web interface are offset based on the camera timezone.  If it is currently 6:00am EST, "now" for a camera in located in PST will be 3:00am.


# S3 and SyncAPI integration
## Use Non-Local Images S3
If you are uploading images to S3, you can configure the web interface to serve images from S3 on the **REMOTE** SyncAPI server.  (This is not necessary on the local server since the related settings are used from the Config Admin tab)
```
sqlite3 -table -header /var/lib/indi-allsky/indi-allsky.sqlite

sqlite> SELECT id, name, friendlyName, web_nonlocal_images, web_local_images_admin FROM camera;
+----+------------------+--------------+---------------------+------------------------+
| id |       name       | friendlyName | web_nonlocal_images | web_local_images_admin |
+----+------------------+--------------+---------------------+------------------------+
| 1  | CCD Simulator    |              | 0                   | 0                      |
| 2  | ZWO CCD ASI290MM |              | 0                   | 0                      |
+----+------------------+--------------+---------------------+------------------------+

sqlite> UPDATE camera SET web_nonlocal_images=1 WHERE id=1;
```

### (Optional) Admin local images
If you want to serve local images on admin networks (but serve S3 from non-admin networks) when uploading to S3
```
sqlite> UPDATE camera SET web_nonlocal_images=1 WHERE id=1;
sqlite> UPDATE camera SET web_local_images_admin=1 WHERE id=1;
```


# API Overview

The SyncAPI is roughly idiomatic with a standard REST API, however there are some deviations.

Images and videos have two components that are required for uploads:
1. Metadata (create date, exposure, gain, etc)
1. The file itself

Normally, in a REST service, data is added using a JSON request, however in order to minimize the number of calls required to upload a file, the POST, PUT, and DELETE methods are implemented as a `multipart/form-data` form upload.  The metadata and media file are uploaded as two separate file objects and processed in the same request.

## Endpoints
| Type             | Endpoint                | Note |
| ---------------- | ----------------------- | ---- |
| CAMERA           | sync/v1/camera          |      |
| IMAGE            | sync/v1/image           |      |
| VIDEO            | sync/v1/video           |      |
| MINI_VIDEO       | sync/v1/minivideo       |      |
| KEOGRAM          | sync/v1/keogram         |      |
| STARTRAIL        | sync/v1/startrail       |      |
| STARTRAIL_VIDEO  | sync/v1/startrailvideo  |      |
| PANORAMA_IMAGE   | sync/v1/panoramaimage   |      |
| PANORAMA_VIDEO   | sync/v1/panoramavideo   |      |
| THUMBNAIL        | sync/v1/thumbnail       |      |
| RAW_IMAGE        | sync/v1/rawimage        | optional in `Archive sync` mode |
| FITS_IMAGE       | sync/v1/fitsimage       | optional in `Archive sync` mode |

## Methods
* GET - returns file ID and URI
* POST - upload and add file (will not overwrite existing file)
* PUT - upload and add/overwrite file
* DELETE - delete file

Archive sync uses `POST` on each endpoint's `/lookup` path (for example, `sync/v1/image/lookup`) for authenticated checks without uploading or changing media. This avoids `GET` request bodies that some proxies reject. `sync/v1/camera/lookup` checks receiver readiness; media lookups compare file size and SHA-256. Update both installations to use these endpoints.
