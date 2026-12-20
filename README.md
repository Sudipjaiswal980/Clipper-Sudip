# Clipper Sudip — prototype
Upload a video or supply a permitted YouTube link, choose 5 or 10 clips and duration. The server transcribes speech using faster-whisper tiny, then renders evenly spaced center-cropped 9:16 clips with burned-in subtitles. Output is 360x640 to reduce resource use. Fewer clips may be produced for short videos. This is not semantic highlight detection, face tracking, or a production-ready multi-user service.

## Deploy
1. Create a GitHub repository and upload the contents of this folder (Dockerfile at repository root).
2. In Render create a Web Service, connect the repository, choose Docker and the Free instance if available. Deploy. Render supplies PORT.
3. Open the service URL. Upload a short test video first. First transcription downloads the model, requiring network access and additional time.

Free hosting has limited CPU/RAM, sleeps and has ephemeral storage. Long videos or 5–10 clips may exceed limits or take a long time. Jobs and files disappear on restart; no persistent storage, accounts, cleanup, or production queue. YouTube downloads may fail on cloud hosts due to platform restrictions; use an authorized local upload instead. Only process content you own or have permission to use. Not tested on Render. For private testing only; add authentication, quotas, cleanup and durable job storage before public use.

## Local
Install Docker, then `docker build -t clipforge .` and `docker run --rm -p 10000:10000 clipforge`. Open http://localhost:10000.
