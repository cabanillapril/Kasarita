# Deployment

The existing local workflow remains unchanged:

- Run the backend from `backend` with `python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000`.
- Run the web app from `frontend` with `npm run dev`.
- The local web app continues to use `http://localhost:8000` unless `VITE_API_URL` is set.

The Docker Compose files live here. The app-specific Dockerfiles and `.dockerignore` files stay with their respective projects because Docker builds each component from that folder.

## Try the hosted profile locally

1. Install Docker Desktop with Docker Compose.
2. Copy `backend/.env.example` to `backend/.env`. Configure the Supabase URL and backend key for the same project as the web app. Configure an AI provider key if you want AI tutoring and related generation features.
3. Copy `deployment/.env.example` to `deployment/.env` and fill in that Supabase project's URL and public anon/publishable key.
4. From the repository root, run:

   ```powershell
   docker compose --env-file deployment/.env -f deployment/compose.yml up --build
   ```

5. Open `http://localhost:8080`. Stop the containers with `Ctrl+C`; remove them with `docker compose --env-file deployment/.env -f deployment/compose.yml down`. The bind-mounted data and model folders are retained.

For ESP32 speech output, put the chosen Piper model and its matching `.onnx.json` file in `backend/models`. The default model can be downloaded from `backend` with:

```powershell
python -m piper.download_voices en_US-hfc_female-medium --download-dir models
```

The Faster-Whisper model is fetched on first use and cached in the persistent model folder. First-time downloads can take a while.

## Temporarily access it outside your network

1. Start the Docker Compose stack from the repository root:

   ```powershell
   docker compose --env-file deployment\.env -f deployment\compose.yml up --build -d
   ```

2. In another PowerShell window, start a Cloudflare Quick Tunnel:

   ```powershell
   cloudflared tunnel --url http://localhost:8080
   ```

   If `cloudflared` is not on this Windows machine's PATH, use its installed path:

   ```powershell
   & 'C:\Program Files (x86)\cloudflared\cloudflared.exe' tunnel --url http://localhost:8080
   ```

3. Open the `trycloudflare.com` URL printed by the command on your phone or another networked device.

The temporary URL changes when you start a new tunnel and stops working when the tunnel process or host PC stops. Anyone with the URL can reach the site, so share it only with trusted testers. See [Cloudflare Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/).

## Run it on Oracle Cloud

The same Compose setup can run on an Oracle Linux VM after Docker Engine and the Compose plugin are installed. Copy the project files to the VM, configure `backend/.env` and `deployment/.env` there, and start the services in the background:

```sh
docker compose --env-file deployment/.env -f deployment/compose.yml up --build -d
```

The containers use restart policies so they come back when Docker starts. Keep Docker enabled at VM boot. Keep the backend port private; Compose only exposes the web container on `127.0.0.1:8080`.

Before making it publicly reachable, put an HTTPS reverse proxy or a tunnel with TLS in front of that local port. Do not expose the backend's port 8000 directly. The ESP32 firmware still has its local backend URL compiled into it; remote device use needs a separately configured URL and a verified HTTPS setup before rebuilding and uploading the firmware.

The Compose profile requires Supabase credentials and enforces authenticated backend requests. Supabase Free projects can pause after a period of low activity, so this does not guarantee uninterrupted authentication or database access. Oracle's free VM is also best-effort and has no uptime guarantee.

## Alternatives if Oracle is unavailable

- **Use an always-on computer you own:** Run the same Compose command locally and publish it with [Cloudflare Tunnel](https://developers.cloudflare.com/tunnel/). This avoids opening inbound router ports, but Kasarita is reachable only while that computer and its internet connection are up.
- **Use a paid VPS:** A small Linux VPS with persistent storage is the most direct cloud replacement. Copy the project and environment files, then use the same Compose command. Choose enough CPU and memory for the local Faster-Whisper and Piper models.
- **Use Render Free only for a temporary demo:** Free web services sleep after 15 minutes without traffic, and their filesystem is ephemeral, so local data and models can be lost on restart or redeploy. See [Render's free-service limits](https://render.com/docs/free).
- **Use Cloudflare Pages for only the web frontend:** It can serve the static frontend, but Kasarita's FastAPI backend and speech models still need a separate host.

The Supabase Free inactivity-pause policy applies regardless of where the backend runs. See [Supabase project pausing](https://supabase.com/docs/guides/platform/free-project-pausing).

Never commit `backend/.env` or `deployment/.env`. The browser's Supabase anon/publishable key is public by design; the backend Supabase key, AI provider key, and device token must remain private.
