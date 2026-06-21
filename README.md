# PAN OCR + Asset Assessment Prototype

Local prototype for collecting a mobile number, extracting PAN details from temporary uploads, and estimating visible asset capacity from customer images.

## Run

```powershell
python app/server.py
```

Open:

```text
http://localhost:8000
```

The app works without API keys using mock providers.

## Optional API Keys

Copy `config.example.env` to `.env` or `app/config.env`, then fill in your provider settings.

```text
OCR_PROVIDER=ocrspace
OCRSPACE_API_KEY=your_key
VISION_PROVIDER=gemini
GEMINI_API_KEY=your_key
GEMINI_MODEL=gemini-3.5-flash
```

Then start normally:

```powershell
python app/server.py
```

Local config files are ignored by git.

## Privacy Behavior

- Uploaded images are written only to `tmp_uploads/`.
- Images are deleted immediately after OCR/classification.
- A startup cleanup removes stale temporary files older than one hour.
- Saved records contain only structured fields and AI results, not image files.
