# Deployment

The existing local workflow remains unchanged:

- Run the backend from `backend` with `python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000`.
- Run the web app from `frontend` with `npm run dev`.
- The local web app continues to use `http://localhost:8000` unless `VITE_API_URL` is set.
- On Windows with Git Bash, run `bash run-lan.sh` from the repository root to start both services for phone access. It detects the PC's LAN IP and configures the frontend API URL for that session; open the printed phone URL on a device on the same Wi-Fi.

The Docker Compose files live here. The app-specific Dockerfiles and `.dockerignore` files stay with their respective projects because Docker builds each component from that folder.

## Azure pilot

The temporary Azure pilot is available at:

- Web app: <https://mango-meadow-0db7e0800.3.azurestaticapps.net>
- API: <https://azapiz35m2xi5wmnqa.wonderfulsmoke-3327b649.southeastasia.azurecontainerapps.io>

The frontend uses Free Azure Static Web Apps. The FastAPI backend runs in Azure Container Apps Consumption in Southeast Asia, with scale-to-zero and a maximum of one replica. [The backend image workflow](../../.github/workflows/publish-backend-image.yml) publishes to a public GitHub Container Registry (GHCR) package and deploys the published image. The Container App has been switched to GHCR; the old Basic Azure Container Registry may still exist and incur charges until it is deleted. Backend Supabase, Azure Speech, and Groq keys are stored in Key Vault and read through a managed identity. The existing Supabase project remains the application data store. The backend uses `OPENAI_API_KEY`, `OPENAI_BASE_URL`, and `OPENAI_MODEL` as compatible-client setting names, but the deployed base URL and model point to Groq. AI requests are therefore handled and billed by Groq, not OpenAI; Azure credits do not cover Groq usage. Large local speech models are not included in the cloud image.

The backend's background push scheduler runs only while a Container App replica is running. With the current scale-to-zero setting, it cannot guarantee closed-app reminder, task, or study completion alerts while the app is scaled to zero. A continuously running replica or external scheduled trigger is required for reliable delivery; keeping a replica running may incur additional compute charges. Web push sound remains controlled by browser and operating-system notification settings.

### Temporarily increase Container Apps compute

The current Container App configuration is 1 CPU, 2 GiB memory, and 0–1 replicas. To temporarily run one larger replica (4 CPU, 8 GiB) for a limited period, use:

```powershell
az account set --subscription "d75adb9a-376a-4de7-88c4-e2c0b40983b8"

az containerapp update `
  --name "azapiz35m2xi5wmnqa" `
  --resource-group "rg-kasarita-pilot" `
  --subscription "d75adb9a-376a-4de7-88c4-e2c0b40983b8" `
  --cpu 4 `
  --memory 8Gi `
  --min-replicas 1 `
  --max-replicas 1
```

This changes the live app, may restart its revision, and incurs compute charges; credits may cover eligible costs but do not guarantee the service is free. The change does not expire automatically. After the temporary period, restore the previous compute and scale settings with:

```powershell
az containerapp update `
  --name "azapiz35m2xi5wmnqa" `
  --resource-group "rg-kasarita-pilot" `
  --subscription "d75adb9a-376a-4de7-88c4-e2c0b40983b8" `
  --cpu 1 `
  --memory 2Gi `
  --min-replicas 0 `
  --max-replicas 1
```

### Automatically deploy the Azure API from GHCR

The workflow builds and publishes `ghcr.io/<lowercase-owner>/<lowercase-repository>-backend` and deploys the commit-tagged image to Azure Container Apps on pushes to `main` or `master` that change `backend/**`. It can also be run manually from the Actions tab on either branch. The image is intentionally public, so anyone can pull and inspect the backend image. GitHub currently lists Container registry image storage and bandwidth as free; confirm current terms in [GitHub Packages billing](https://docs.github.com/en/billing/concepts/product-billing/github-packages).

Before the first automatic deployment:

1. Configure Azure workload identity federation (OIDC) for a Microsoft Entra application/service principal. Add federated credentials for both `repo:<OWNER>/<REPOSITORY>:ref:refs/heads/main` and `repo:<OWNER>/<REPOSITORY>:ref:refs/heads/master`, using audience `api://AzureADTokenExchange`. Assign the **Container Apps Contributor** role to the service principal on resource group `rg-kasarita-pilot`.
2. In GitHub **Settings → Secrets and variables → Actions**, add repository secrets `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, and `AZURE_SUBSCRIPTION_ID` with the corresponding Entra application and Azure identifiers. No client secret is needed.
3. Add repository variables `AZURE_RESOURCE_GROUP` (`rg-kasarita-pilot`) and `AZURE_CONTAINER_APP_NAME`. Find the app name with `az containerapp list --resource-group rg-kasarita-pilot --query "[].name" --output table`.
4. In the published package's GitHub settings, set **Package visibility** to **Public**. GHCR packages are private by default; the Container App must be able to pull the image without credentials.

After setup, a backend commit to `main` or `master` builds the image, publishes it to GHCR, then updates the Container App to that exact commit's image. The workflow uses OIDC rather than a stored Azure password. Wait for the new revision to become healthy, then test the deployed API and frontend.

For a manual fallback, update the Container App to a published image:

```powershell
az containerapp update --name <CONTAINER_APP_NAME> --resource-group rg-kasarita-pilot --image ghcr.io/<lowercase-owner>/<lowercase-repository>-backend:<COMMIT_SHA>
```

After confirming the Container App runs from GHCR, find the old registry with `az acr list --resource-group rg-kasarita-pilot --query "[].name" --output table`, then delete only that specific registry:

   ```powershell
   az acr delete --name <ACR_NAME> --resource-group rg-kasarita-pilot --yes
   ```

   Do not delete ACR before the Container App is successfully running from GHCR. Removing the registry from Bicep does not delete an existing registry from an incremental deployment.

### Automatically deploy the frontend

The frontend workflow builds the Vite app and deploys it to Azure Static Web Apps when files under `Kasarita/frontend/**` change on `main` or `master`. Before the first deployment, add the following GitHub repository settings:

- Secret `AZURE_STATIC_WEB_APPS_API_TOKEN`: get the token from the existing Static Web App and pipe it directly into `gh` so it is not printed:

  ```powershell
  $repo = "cabanillapril/Kasarita"
  $rg = "rg-kasarita-pilot"
  az staticwebapp list --resource-group $rg --query "[].{name:name,hostname:defaultHostname}" --output table
  $swaName = "<name shown above>"
  az staticwebapp secrets list --name $swaName --resource-group $rg --query properties.apiKey --output tsv | gh secret set AZURE_STATIC_WEB_APPS_API_TOKEN --repo $repo
  ```

- Repository variables `VITE_API_URL`, `VITE_SUPABASE_URL`, and `VITE_SUPABASE_ANON_KEY`. Set them with `gh variable set`; use the production API URL and the frontend's Supabase project URL and public anon/publishable key. Never use a Supabase service-role key in the frontend.

For example:

```powershell
$repo = "cabanillapril/Kasarita"
gh variable set VITE_API_URL --repo $repo --body "https://azapiz35m2xi5wmnqa.wonderfulsmoke-3327b649.southeastasia.azurecontainerapps.io"
gh variable set VITE_SUPABASE_URL --repo $repo --body "<your Supabase project URL>"
gh variable set VITE_SUPABASE_ANON_KEY --repo $repo --body "<your Supabase public anon/publishable key>"
```

After the workflow and settings are on GitHub, pushing a frontend change to `main` or `master` deploys the new UI. Run `gh workflow run deploy-frontend.yml --repo cabanillapril/Kasarita --ref main` to test immediately; this updates the live site.

The Bicep template now accepts a public `containerImage` parameter and no longer provisions or configures ACR. It remains an initial-provisioning template, not a complete representation of the live pilot; do not redeploy it to the active pilot without restoring the real Key Vault references and public ingress. Supply `containerImage` when deploying the template.

### Azure streaming speech recognition

When `AZURE_SPEECH_KEY` and `AZURE_SPEECH_REGION` are configured, **Settings → Voice Controls → Speech Recognition** offers Azure Speech-to-Text. The pilot's Speech resource is on Free (F0): Azure lists 5 hours per month of real-time speech recognition at no charge; its Free tier stops accepting requests when the allowance is exhausted. Standard neural text-to-speech has a separate 500,000-character monthly allowance. Do not switch the resource to Standard (S0) if you need to avoid usage charges. See [Azure Speech pricing](https://azure.microsoft.com/en-us/pricing/details/speech/).

Before deploying the backend that removes Sherpa, confirm [`backend/migrations/004_azure_speech_stt.sql`](../backend/migrations/004_azure_speech_stt.sql) has been applied, then apply [`backend/migrations/005_remove_sherpa_stt.sql`](../backend/migrations/005_remove_sherpa_stt.sql) in the Supabase SQL Editor. Migration 005 converts existing Sherpa selections to Whisper `base.en` and removes Sherpa from the allowed model values. The backend sends the completed 16-kHz mono recording to the Speech SDK push stream and waits for a final transcript; the current ESP32 protocol uploads the recording first, so it does not deliver interim captions while recording.

### ESP32 local/Azure backend selection

Both backend choices use the same PlatformIO environment and build cache. In `include/backend_target.h`, leave `KASARITA_AZURE_CLOUD` commented out for the local backend, or uncomment it for Azure. Only `src/backend_bridge.cpp` needs recompilation when switching this setting; do not run a clean build.

Build from the repository root with:

```powershell
pio run -e esp32-s3-n16r8
```

To flash the selected backend:

```powershell
pio run -e esp32-s3-n16r8 -t upload
```

Azure mode uses the existing Wi-Fi settings in `src/backend_bridge.cpp`; that network must have internet access. It waits for NTP time synchronization so Azure TLS certificates can be verified. Azure Container Apps may scale to zero, so the first cloud request can take longer. The device also needs a linked RFID card and suitable cloud speech selections (Azure Speech and Whisper).

The firmware binary contains the device-auth token. Do not share or commit it. Keep the local backend token and Azure Key Vault token in sync if you rotate the device token.

The pilot resources are grouped in `rg-kasarita-pilot`. The Bicep template is for initial provisioning and requires a public GHCR `containerImage` parameter. It does not represent the active pilot's Key Vault references or public ingress; do not redeploy it to the active pilot as-is.

Azure budget alerts are not a hard spending cap. Until the GHCR switch is complete, the existing Basic registry can still incur charges while idle; log ingestion may also incur charges. To remove the cloud pilot before the credits expire, run:

```powershell
az group delete --name rg-kasarita-pilot --yes --no-wait
```

This removes the Azure pilot only; it does not change the local Docker Compose or development setup below.

## Try the hosted profile locally

1. Install Docker Desktop with Docker Compose.
2. Copy `backend/.env.example` to `backend/.env`. Configure the Supabase URL and backend key for the same project as the web app. Configure an AI provider key if you want AI tutoring and related generation features.
3. Copy `deployment/.env.example` to `deployment/.env` and fill in that Supabase project's URL and public anon/publishable key.
4. From the repository root, run:

   ```powershell
   docker compose --env-file deployment/.env -f deployment/compose.yml up --build
   ```

5. Open `http://localhost:8080`. Stop the containers with `Ctrl+C`; remove them with `docker compose --env-file deployment/.env -f deployment/compose.yml down`. The bind-mounted data and model folders are retained.

## Run on another computer with Docker

These steps install the web app and backend together on the computer that will host Kasarita.

### Apps to install first

- **Docker Desktop** on Windows or macOS. It includes Docker Engine and Docker Compose; start it and wait until the engine is running. On Linux, install Docker Engine and the Docker Compose plugin instead.
- **Git** if you plan to clone the repository. You can skip Git if you copy the complete repository or download it as a ZIP.
- **A web browser** to open Kasarita at `http://localhost:8080`.
- **`cloudflared` (optional)** on the Docker host if you want to use the Quick Tunnel instructions below to reach Kasarita from outside your local network. It is not needed for local or LAN-only use. See [Cloudflare Tunnel setup](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/).

You do not need to install Python or Node.js on the host for the Docker setup; the images provide the backend and frontend runtimes.

1. Start Docker Desktop. On Linux, make sure Docker Engine is running.
2. Clone or copy the complete Kasarita repository onto that computer. The repository root must contain `backend`, `frontend`, and `deployment`.
3. Open PowerShell in the repository root and create the environment files:

   ```powershell
   Copy-Item backend\.env.example backend\.env
   Copy-Item deployment\.env.example deployment\.env
   ```

   On macOS or Linux, use:

   ```sh
   cp backend/.env.example backend/.env
   cp deployment/.env.example deployment/.env
   ```

4. Edit `backend\.env` and `deployment\.env` on the host computer:
   - In `backend\.env`, set `SUPABASE_URL` and the private server-side `SUPABASE_KEY` for the same Supabase project. Set an AI provider key if you want AI tutoring. Replace the example device token and chip hash pepper with private random values if using device authentication.
   - In `deployment\.env`, set `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` for that same project. The browser key is public; never put the private backend key here.
   - Do not commit either `.env` file or share the backend key, AI key, device token, or chip hash pepper.
5. From the repository root, build and start the services:

   ```powershell
   docker compose --env-file deployment\.env -f deployment\compose.yml up --build -d
   ```

   On macOS or Linux, use:

   ```sh
   docker compose --env-file deployment/.env -f deployment/compose.yml up --build -d
   ```

6. Check that the services are running, then open the app in a browser on the host computer:

   ```powershell
   docker compose --env-file deployment\.env -f deployment\compose.yml ps
   ```

   The frontend is available at `http://localhost:8080`. The image build takes longer the first time; the Whisper model is downloaded when first needed, and Piper voice files must be added separately as described below.

7. To stop the services while retaining the database and model files:

   ```powershell
   docker compose --env-file deployment\.env -f deployment\compose.yml down
   ```

   On macOS or Linux:

   ```sh
   docker compose --env-file deployment/.env -f deployment/compose.yml down
   ```

By default, the frontend port is bound to `127.0.0.1`, so only browsers on the host computer can connect. To access it from another computer on the same trusted LAN, change the frontend port mapping in `deployment\compose.yml` from `127.0.0.1:8080:80` to `8080:80`, allow TCP port 8080 in the host firewall, and browse to `http://<host-LAN-IP>:8080`. For public access, use an HTTPS reverse proxy or tunnel instead; do not expose backend port 8000 directly.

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
