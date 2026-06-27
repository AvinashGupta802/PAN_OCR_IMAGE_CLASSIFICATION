from __future__ import annotations

import base64
import cgi
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from urllib import request
from urllib.error import HTTPError, URLError


ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"
DATA_DIR = ROOT / "data"
TMP_DIR = ROOT / "tmp_uploads"
DB_PATH = DATA_DIR / "prototype.sqlite3"
CONFIG_PATHS = [ROOT.parent / ".env", ROOT.parent / "config.env", ROOT / "config.env"]

PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
DOB_RE = re.compile(r"\b(?:[0-3]?\d[/.-][01]?\d[/.-](?:19|20)\d{2})\b")


def load_config_files() -> None:
    protected_keys = set(os.environ)
    for config_path in CONFIG_PATHS:
        if not config_path.exists():
            continue
        for raw_line in config_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in protected_keys:
                os.environ[key] = value


def ensure_dirs() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    TMP_DIR.mkdir(exist_ok=True)
    cleanup_tmp_uploads()


def cleanup_tmp_uploads(max_age_seconds: int = 3600) -> None:
    now = time.time()
    for path in TMP_DIR.glob("*"):
        if path.is_file() and now - path.stat().st_mtime > max_age_seconds:
            path.unlink(missing_ok=True)


def init_db() -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS submissions (
                id TEXT PRIMARY KEY,
                mobile_number TEXT NOT NULL,
                consent INTEGER NOT NULL,
                pan_number TEXT,
                full_name TEXT,
                father_name TEXT,
                date_of_birth TEXT,
                pan_confidence TEXT,
                pan_status TEXT,
                pan_sources TEXT,
                asset_type TEXT,
                asset_category TEXT,
                asset_confidence TEXT,
                asset_observations TEXT,
                asset_reason TEXT,
                asset_status TEXT,
                asset_assessments TEXT,
                overall_asset_category TEXT,
                overall_asset_confidence TEXT,
                overall_asset_reason TEXT,
                pan_confirmation_status TEXT,
                asset_confirmation_status TEXT,
                final_reviewer_category TEXT,
                final_reviewer_reason TEXT,
                reviewer_feedback TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        existing = {row[1] for row in conn.execute("PRAGMA table_info(submissions)")}
        migrations = {
            "pan_sources": "TEXT",
            "asset_assessments": "TEXT",
            "overall_asset_category": "TEXT",
            "overall_asset_confidence": "TEXT",
            "overall_asset_reason": "TEXT",
            "pan_confirmation_status": "TEXT",
            "asset_confirmation_status": "TEXT",
            "final_reviewer_category": "TEXT",
            "final_reviewer_reason": "TEXT",
        }
        for column, column_type in migrations.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE submissions ADD COLUMN {column} {column_type}")


def json_response(handler: BaseHTTPRequestHandler, status: int, payload: dict) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def save_upload(field_item: cgi.FieldStorage) -> Path:
    suffix = Path(field_item.filename or "upload.bin").suffix or ".bin"
    target = TMP_DIR / f"{uuid.uuid4().hex}{suffix}"
    with target.open("wb") as out:
        shutil.copyfileobj(field_item.file, out)
    return target


def uploaded_files(form: cgi.FieldStorage, *field_names: str) -> list[cgi.FieldStorage]:
    files: list[cgi.FieldStorage] = []
    for name in field_names:
        if name not in form:
            continue
        value = form[name]
        items = value if isinstance(value, list) else [value]
        files.extend(item for item in items if item.filename)
    return files


def read_request_json(handler: BaseHTTPRequestHandler) -> dict:
    length = int(handler.headers.get("Content-Length", "0"))
    raw = handler.rfile.read(length) if length else b"{}"
    return json.loads(raw.decode("utf-8") or "{}")


def parse_json_field(value: str, fallback):
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def mask_pan(value: str) -> str:
    if len(value) != 10:
        return value
    return f"{value[:5]}****{value[-1]}"


def mask_mobile(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    if len(digits) < 6:
        return value
    return f"{digits[:2]}******{digits[-2:]}"


def parse_pan_text(raw_text: str) -> dict:
    normalized = re.sub(r"[ \t]+", " ", raw_text.upper())
    lines = [line.strip() for line in normalized.splitlines() if line.strip()]
    pan_match = PAN_RE.search(normalized)
    dob_match = DOB_RE.search(normalized)

    full_name = extract_line_after_label(lines, "name", blocked_labels=("FATHER", "DATE", "BIRTH", "SIGNATURE"))
    father_name = extract_line_after_label(lines, "father", blocked_labels=("DATE", "BIRTH", "SIGNATURE"))
    dob = extract_date_after_label(lines, "DATE OF BIRTH") or (dob_match.group(0) if dob_match else "")

    ignored = {
        "INCOME TAX DEPARTMENT",
        "GOVT. OF INDIA",
        "GOVERNMENT OF INDIA",
        "PERMANENT ACCOUNT NUMBER",
        "SIGNATURE",
    }
    name_candidates = [
        line
        for line in lines
        if not PAN_RE.search(line)
        and not DOB_RE.search(line)
        and line not in ignored
        and not looks_like_label(line)
        and len(line) > 3
        and is_person_name_line(line)
    ]

    return {
        "pan_number": pan_match.group(0) if pan_match else "",
        "full_name": title_name(full_name or (name_candidates[0] if name_candidates else "")),
        "father_name": title_name(father_name or (name_candidates[1] if len(name_candidates) > 1 else "")),
        "date_of_birth": dob,
        "confidence": "Medium" if pan_match else "Low",
        "raw_text": raw_text,
        "parser_version": "pan_label_v2",
    }


def extract_line_after_label(lines: list[str], label: str, blocked_labels: tuple[str, ...]) -> str:
    for index, line in enumerate(lines):
        if not has_pan_label(line, label):
            continue
        for candidate in lines[index + 1 : index + 5]:
            if any(blocked in candidate for blocked in blocked_labels):
                break
            if is_person_name_line(candidate):
                return candidate
    return ""


def has_pan_label(line: str, label: str) -> bool:
    if label == "name":
        return "FATHER" not in line and re.search(r"(^|[\s/])NAME\b", line) is not None
    if label == "father":
        return "FATHER" in line and "NAME" in line
    return label.upper() in line


def extract_date_after_label(lines: list[str], label: str) -> str:
    for index, line in enumerate(lines):
        if label not in line and not ("DATE" in line and "BIRTH" in line):
            continue
        for candidate in lines[index : index + 4]:
            match = DOB_RE.search(candidate)
            if match:
                return match.group(0)
    return ""


def looks_like_label(line: str) -> bool:
    label_words = ("NAME", "FATHER", "DATE", "BIRTH", "SIGNATURE", "ACCOUNT", "GOVT", "INCOME", "TAX")
    return "/" in line or any(word in line for word in label_words)


def is_person_name_line(line: str) -> bool:
    cleaned = re.sub(r"[^A-Z .'-]", "", line).strip()
    if cleaned != line.strip():
        return False
    words = [word for word in cleaned.replace(".", " ").replace("'", " ").replace("-", " ").split() if word]
    return 2 <= len(words) <= 5 and all(len(word) >= 2 for word in words)


def title_name(value: str) -> str:
    return " ".join(word.capitalize() for word in value.split())


def merge_pan_results(results: list[dict]) -> dict:
    raw_text = "\n".join(result.get("raw_text", "") for result in results)
    merged = parse_pan_text(raw_text)
    for field in ("pan_number", "full_name", "father_name", "date_of_birth"):
        if not merged.get(field):
            merged[field] = next((result.get(field, "") for result in results if result.get(field)), "")

    statuses = [result.get("status", "success") for result in results]
    merged["status"] = "success" if any(status == "success" for status in statuses) else statuses[0]
    merged["confidence"] = "Medium" if merged.get("pan_number") else "Low"
    merged["sources"] = [
        {
            "filename": result.get("filename", "upload"),
            "status": result.get("status", ""),
            "confidence": result.get("confidence", ""),
        }
        for result in results
    ]
    return merged


def confidence_rank(confidence: str) -> int:
    return {"Low": 1, "Medium": 2, "High": 3}.get(confidence, 1)


def capacity_rank(category: str) -> int:
    return {
        "Basic visible capacity": 1,
        "Moderate visible capacity": 2,
        "Strong visible capacity": 3,
        "Unclear / needs manual review": 0,
    }.get(category, 0)


def aggregate_asset_results(asset_type: str, results: list[dict]) -> dict:
    if not results:
        return {
            "asset_type": asset_type,
            "category": "Unclear / needs manual review",
            "confidence": "Low",
            "observations": [],
            "detected_assets": [],
            "condition": "",
            "quality_indicators": [],
            "uncertainties": [],
            "reason": "No images were provided for this category.",
            "status": "empty",
            "image_count": 0,
            "items": [],
        }

    best = max(results, key=lambda item: capacity_rank(item.get("category", "")))
    observations: list[str] = []
    detected_assets: list[str] = []
    quality_indicators: list[str] = []
    uncertainties: list[str] = []
    for index, result in enumerate(results, start=1):
        for observation in result.get("observations", []):
            observations.append(f"Image {index}: {observation}")
        detected_assets.extend(result.get("detected_assets", []))
        quality_indicators.extend(result.get("quality_indicators", []))
        uncertainties.extend(result.get("uncertainties", []))

    return {
        "asset_type": asset_type,
        "category": best.get("category", "Unclear / needs manual review"),
        "confidence": min((result.get("confidence", "Low") for result in results), key=confidence_rank),
        "observations": observations[:8],
        "detected_assets": unique_strings(detected_assets)[:8],
        "condition": best.get("condition", ""),
        "quality_indicators": unique_strings(quality_indicators)[:8],
        "uncertainties": unique_strings(uncertainties)[:8],
        "reason": f"Assessment based on {len(results)} {asset_type} image(s). {best.get('reason', '')}".strip(),
        "status": "success" if any(result.get("status") == "success" for result in results) else results[0].get("status", "success"),
        "image_count": len(results),
        "items": results,
    }


def unique_strings(values: list[str]) -> list[str]:
    seen = set()
    output = []
    for value in values:
        cleaned = str(value).strip()
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            output.append(cleaned)
    return output


def aggregate_overall_assessment(categories: dict[str, dict]) -> dict:
    assessed = [value for value in categories.values() if value.get("image_count", 0) > 0]
    if not assessed:
        return {
            "category": "Unclear / needs manual review",
            "confidence": "Low",
            "reason": "No asset images were provided.",
        }

    best = max(assessed, key=lambda item: capacity_rank(item.get("category", "")))
    category_names = ", ".join(item["asset_type"].title() for item in assessed)
    return {
        "category": best.get("category", "Unclear / needs manual review"),
        "confidence": min((item.get("confidence", "Low") for item in assessed), key=confidence_rank),
        "reason": f"Overall assessment combines {category_names}. Strongest visible signal came from {best['asset_type']}.",
    }


class OCRProvider:
    def extract_pan(self, image_path: Path) -> dict:
        raise NotImplementedError


class MockOCRProvider(OCRProvider):
    def extract_pan(self, image_path: Path) -> dict:
        return {
            "pan_number": "ABCDE1234F",
            "full_name": "Sample Customer",
            "father_name": "Sample Parent",
            "date_of_birth": "01/01/1990",
            "confidence": "Low",
            "raw_text": "Mock OCR result. Configure OCR_PROVIDER=ocrspace for real OCR.",
            "status": "mock",
        }


class OCRSpaceProvider(OCRProvider):
    endpoint = "https://api.ocr.space/parse/image"

    def __init__(self) -> None:
        self.api_key = os.getenv("OCRSPACE_API_KEY", "helloworld")

    def extract_pan(self, image_path: Path) -> dict:
        boundary = f"----panocr{uuid.uuid4().hex}"
        image_bytes = image_path.read_bytes()
        content_type = mimetypes.guess_type(image_path.name)[0] or "application/octet-stream"
        parts = [
            self._field(boundary, "apikey", self.api_key),
            self._field(boundary, "language", "eng"),
            self._field(boundary, "OCREngine", "2"),
            self._file(boundary, "file", image_path.name, content_type, image_bytes),
            f"--{boundary}--\r\n".encode("utf-8"),
        ]
        body = b"".join(parts)
        req = request.Request(
            self.endpoint,
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError) as exc:
            raise RuntimeError(f"OCR.space request failed: {exc}") from exc

        parsed = payload.get("ParsedResults") or []
        raw_text = "\n".join(item.get("ParsedText", "") for item in parsed)
        fields = parse_pan_text(raw_text)
        fields["status"] = "success" if raw_text else "failed"
        return fields

    @staticmethod
    def _field(boundary: str, name: str, value: str) -> bytes:
        return (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n"
        ).encode("utf-8")

    @staticmethod
    def _file(boundary: str, name: str, filename: str, content_type: str, data: bytes) -> bytes:
        header = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
        return header + data + b"\r\n"


class VisionProvider:
    def assess_asset(self, image_path: Path, asset_type: str) -> dict:
        raise NotImplementedError

    def assess_assets(self, image_paths: list[Path], asset_type: str) -> dict:
        return aggregate_asset_results(asset_type, [self.assess_asset(path, asset_type) for path in image_paths])


class MockVisionProvider(VisionProvider):
    def assess_asset(self, image_path: Path, asset_type: str) -> dict:
        return {
            "asset_type": asset_type,
            "category": "Unclear / needs manual review",
            "confidence": "Low",
            "detected_assets": [f"Mock {asset_type or 'asset'} image"],
            "condition": "Not assessed",
            "quality_indicators": [],
            "uncertainties": ["No live vision provider is configured."],
            "observations": [
                f"Mock assessment for {asset_type or 'asset'} image.",
                "Configure VISION_PROVIDER=gemini for real image assessment.",
            ],
            "reason": "No live vision provider is configured.",
            "status": "mock",
        }


class GeminiVisionProvider(VisionProvider):
    def __init__(self) -> None:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is required when VISION_PROVIDER=gemini")
        self.model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")
        self.endpoint = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={api_key}"
        )

    def assess_asset(self, image_path: Path, asset_type: str) -> dict:
        return self.assess_assets([image_path], asset_type)

    def assess_assets(self, image_paths: list[Path], asset_type: str) -> dict:
        prompt = (
            "Analyze only visible assets in these image(s) for a prototype field-verification tool. "
            "Do not infer identity, caste, religion, gender, exact income, or loan approval. "
            "Do not use people's appearance or protected attributes. "
            "Return only JSON with keys asset_type, image_count, detected_assets, condition, "
            "quality_indicators, uncertainties, observations, category, confidence, reason. "
            "detected_assets, quality_indicators, uncertainties, and observations must be arrays of short strings. "
            "condition should be a short phrase like poor, average, good, premium, mixed, or unclear. "
            "confidence must be Low, Medium, or High. "
            "category must be one of: Basic visible capacity, Moderate visible capacity, "
            "Strong visible capacity, Unclear / needs manual review. "
            f"Declared asset type: {asset_type or 'unknown'}."
        )
        parts = [{"text": prompt}]
        for image_path in image_paths:
            mime_type = mimetypes.guess_type(image_path.name)[0] or "image/jpeg"
            parts.append(
                {
                    "inline_data": {
                        "mime_type": mime_type,
                        "data": base64.b64encode(image_path.read_bytes()).decode("ascii"),
                    }
                }
            )
        payload = {
            "contents": [
                {"parts": parts}
            ],
            "generationConfig": {"response_mime_type": "application/json"},
        }
        req = request.Request(
            self.endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=45) as resp:
                response_payload = json.loads(resp.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError) as exc:
            raise RuntimeError(f"Gemini request failed: {exc}") from exc

        text = response_payload["candidates"][0]["content"]["parts"][0]["text"]
        data = json.loads(text)
        return {
            "asset_type": asset_type,
            "image_count": len(image_paths),
            "detected_assets": data.get("detected_assets", []),
            "condition": data.get("condition", ""),
            "quality_indicators": data.get("quality_indicators", []),
            "uncertainties": data.get("uncertainties", []),
            "category": data.get("category", "Unclear / needs manual review"),
            "confidence": data.get("confidence", "Low"),
            "observations": data.get("observations", []),
            "reason": data.get("reason", ""),
            "status": "success",
            "items": [],
        }


def get_ocr_provider() -> OCRProvider:
    provider = os.getenv("OCR_PROVIDER", "mock").lower()
    if provider == "ocrspace":
        return OCRSpaceProvider()
    return MockOCRProvider()


def get_vision_provider() -> VisionProvider:
    provider = os.getenv("VISION_PROVIDER", "mock").lower()
    if provider == "gemini":
        return GeminiVisionProvider()
    return MockVisionProvider()


class AppHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/":
            self.serve_static("index.html")
            return
        if parsed.path.startswith("/static/"):
            self.serve_static(parsed.path.removeprefix("/static/"))
            return
        if parsed.path == "/api/submissions":
            self.handle_submissions_list(parsed.query)
            return
        json_response(self, 404, {"error": "Not found"})

    def do_POST(self) -> None:
        if self.path == "/api/pan/extract":
            self.handle_pan_extract()
            return
        if self.path == "/api/assets/assess":
            self.handle_asset_assess()
            return
        if self.path == "/api/submissions":
            self.handle_submission()
            return
        json_response(self, 404, {"error": "Not found"})

    def serve_static(self, relative_path: str) -> None:
        file_path = (STATIC_DIR / relative_path).resolve()
        if STATIC_DIR.resolve() not in file_path.parents and file_path != STATIC_DIR.resolve():
            json_response(self, 403, {"error": "Forbidden"})
            return
        if not file_path.exists() or not file_path.is_file():
            json_response(self, 404, {"error": "Not found"})
            return
        mime_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        body = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def parse_multipart(self) -> cgi.FieldStorage:
        return cgi.FieldStorage(
            fp=self.rfile,
            headers=self.headers,
            environ={
                "REQUEST_METHOD": "POST",
                "CONTENT_TYPE": self.headers.get("Content-Type"),
            },
        )

    def handle_pan_extract(self) -> None:
        form = self.parse_multipart()
        uploads = uploaded_files(form, "pan_front", "pan_back", "pan_combined", "pan_files", "pan_image")
        if not uploads:
            json_response(self, 400, {"error": "At least one PAN image or PDF is required"})
            return

        image_paths = [save_upload(upload) for upload in uploads]
        try:
            provider = get_ocr_provider()
            results = []
            for upload, image_path in zip(uploads, image_paths):
                result = provider.extract_pan(image_path)
                result["filename"] = upload.filename
                results.append(result)
            result = merge_pan_results(results)
            json_response(self, 200, result)
        except Exception as exc:
            json_response(self, 502, {"error": str(exc), "status": "failed"})
        finally:
            for image_path in image_paths:
                image_path.unlink(missing_ok=True)

    def handle_asset_assess(self) -> None:
        form = self.parse_multipart()
        category_fields = {
            "house": ("house_images",),
            "shop": ("shop_images",),
            "vehicle": ("vehicle_images",),
            "other": ("other_images",),
        }
        legacy_asset_type = form.getfirst("asset_type", "")
        if legacy_asset_type:
            category_fields[legacy_asset_type] = category_fields.get(legacy_asset_type, tuple()) + ("asset_image", "asset_images")

        grouped_uploads = {
            asset_type: uploaded_files(form, *field_names)
            for asset_type, field_names in category_fields.items()
        }
        if not any(grouped_uploads.values()):
            json_response(self, 400, {"error": "At least one asset image is required"})
            return

        grouped_paths = {
            asset_type: [save_upload(upload) for upload in uploads]
            for asset_type, uploads in grouped_uploads.items()
            if uploads
        }
        try:
            provider = get_vision_provider()
            categories = {
                asset_type: provider.assess_assets(paths, asset_type)
                for asset_type, paths in grouped_paths.items()
            }
            overall = aggregate_overall_assessment(categories)
            json_response(self, 200, {"overall": overall, "categories": categories, "status": "success"})
        except Exception as exc:
            json_response(self, 502, {"error": str(exc), "status": "failed"})
        finally:
            for paths in grouped_paths.values():
                for image_path in paths:
                    image_path.unlink(missing_ok=True)

    def handle_submission(self) -> None:
        payload = read_request_json(self)
        submission_id = uuid.uuid4().hex
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute(
                """
                INSERT INTO submissions (
                    id, mobile_number, consent, pan_number, full_name, father_name,
                    date_of_birth, pan_confidence, pan_status, pan_sources, asset_type,
                    asset_category, asset_confidence, asset_observations,
                    asset_reason, asset_status, asset_assessments,
                    overall_asset_category, overall_asset_confidence, overall_asset_reason,
                    pan_confirmation_status, asset_confirmation_status,
                    final_reviewer_category, final_reviewer_reason,
                    reviewer_feedback
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    submission_id,
                    payload.get("mobile_number", ""),
                    1 if payload.get("consent") else 0,
                    payload.get("pan_number", ""),
                    payload.get("full_name", ""),
                    payload.get("father_name", ""),
                    payload.get("date_of_birth", ""),
                    payload.get("pan_confidence", ""),
                    payload.get("pan_status", ""),
                    json.dumps(payload.get("pan_sources", [])),
                    payload.get("asset_type", ""),
                    payload.get("asset_category", ""),
                    payload.get("asset_confidence", ""),
                    json.dumps(payload.get("asset_observations", [])),
                    payload.get("asset_reason", ""),
                    payload.get("asset_status", ""),
                    json.dumps(payload.get("asset_assessments", {})),
                    payload.get("overall_asset_category", ""),
                    payload.get("overall_asset_confidence", ""),
                    payload.get("overall_asset_reason", ""),
                    payload.get("pan_confirmation_status", ""),
                    payload.get("asset_confirmation_status", ""),
                    payload.get("final_reviewer_category", ""),
                    payload.get("final_reviewer_reason", ""),
                    payload.get("reviewer_feedback", ""),
                ),
            )
        json_response(self, 201, {"id": submission_id, "status": "saved"})

    def handle_submissions_list(self, query: str) -> None:
        params = parse_qs(query)
        limit = min(int(params.get("limit", ["20"])[0]), 100)
        with sqlite3.connect(DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT * FROM submissions
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        submissions = []
        for row in rows:
            item = dict(row)
            item["mobile_number_masked"] = mask_mobile(item.get("mobile_number", ""))
            item["pan_number_masked"] = mask_pan(item.get("pan_number", ""))
            item["pan_sources"] = parse_json_field(item.get("pan_sources", ""), [])
            item["asset_observations"] = parse_json_field(item.get("asset_observations", ""), [])
            item["asset_assessments"] = parse_json_field(item.get("asset_assessments", ""), {})
            item.pop("mobile_number", None)
            item.pop("pan_number", None)
            submissions.append(item)

        json_response(self, 200, {"submissions": submissions})

    def log_message(self, format: str, *args) -> None:
        # Avoid logging request bodies or extracted sensitive document text.
        print(f"{self.address_string()} - {format % args}")


def main() -> None:
    load_config_files()
    ensure_dirs()
    init_db()
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8000"))
    server = ThreadingHTTPServer((host, port), AppHandler)
    print(f"Prototype running at http://{host}:{port}")
    print("Using OCR_PROVIDER=%s VISION_PROVIDER=%s" % (os.getenv("OCR_PROVIDER", "mock"), os.getenv("VISION_PROVIDER", "mock")))
    server.serve_forever()


if __name__ == "__main__":
    main()
