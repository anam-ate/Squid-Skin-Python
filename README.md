# Squid LED controller (Python / Flask)

Web UI (same look as the Node version) plus a background loop that sends animation frames to a Teensy over **UDP**. Intended for a **Raspberry Pi** on the same LAN as your phone or laptop.

## Push this repo to GitHub

On your PC (inside this folder, which is its own git repo):

1. Create a **new empty repository** on GitHub (no README/license if you already have commits here).
2. Add the remote and push (replace `YOUR_USER` and `YOUR_REPO`):

```bash
cd squid-led-python
git branch -M main
git remote add origin https://github.com/YOUR_USER/YOUR_REPO.git
git push -u origin main
```

If GitHub shows `master` instead of `main`, either rename the branch locally as above or push with `git push -u origin master`.

## Run on Raspberry Pi (manual)

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git

git clone https://github.com/YOUR_USER/YOUR_REPO.git squid-led-python
cd squid-led-python
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

export TEENSY_IP=192.168.0.50
export TEENSY_PORT=6000
export HOST=0.0.0.0
export PORT=3000
python app.py
```

Open on the Pi: `http://localhost:3000`  
From your phone (same Wi‑Fi): `http://<pi-ip-address>:3000`

## systemd autostart (replace Node service)

1. **Stop and disable** your old Node-based service so port 3000 is free, for example:

```bash
sudo systemctl list-units --type=service | grep -iE 'node|squid|skin'
sudo systemctl disable --now NAME_OF_OLD_SERVICE.service
```

2. Install this service (adjust **User**, paths, and **TEENSY_IP**):

```bash
cd ~/squid-led-python
sudo cp deploy/squid-led-flask.service /etc/systemd/system/
sudo nano /etc/systemd/system/squid-led-flask.service   # edit User, paths, TEENSY_IP
sudo systemctl daemon-reload
sudo systemctl enable --now squid-led-flask
sudo systemctl status squid-led-flask
```

3. Logs:

```bash
journalctl -u squid-led-flask -f
```

## Notes

- **Port 3000** must not be used by another process; change `PORT` if needed and open that port on the Pi firewall if you use one.
- **Audio-reactive LEDs**: the analyser runs in the **browser**; the Pi sends noise/effector-based frames unless you add server-side audio later.
- **`pin_nodes.json`** is bundled for your layout; update it if your hardware mapping changes.
