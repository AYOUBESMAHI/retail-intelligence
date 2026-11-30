# n8n Workflows & Containerized API Deployment

This folder contains the n8n workflow exports used to schedule scraping, process promotions, power the **Retail Assistant** Telegram bot (`Retail Assistant.PNG`), and generate reports:

- `Daily Data Collection & Promotion Processing.json`
- `Automated Market Intelligence & Reporting.json`

## Build & Run the Containerized API

Run from the project root (`retail-intelligence/`). Make sure the Docker network exists first (`docker network create ai-net` if you have not created it yet) and `.env` is configured.

```bash
docker build -t retail-intelligence-api .
docker rm -f retail-intelligence-api
docker run -d \
  --name retail-intelligence-api \
  --restart unless-stopped \
  --init \
  --network ai-net \
  --network-alias retail-api \
  --env-file .env \
  -e TZ=Africa/Casablanca \
  -e USE_CHROME_CHANNEL=true \
  -p 8000:8000 \
  --shm-size 1g \
  -v "$(pwd)/data:/app/data" \
  retail-intelligence-api
docker logs -f retail-intelligence-api
docker exec retail-intelligence-api google-chrome --version
```

Once running on the `ai-net` network, n8n HTTP Request nodes can call the API at `http://retail-api:8000` (for example `POST http://retail-api:8000/scrape`, `POST http://retail-api:8000/promotions/process-daily`, and `GET http://retail-api:8000/jobs/{job_id}`).

