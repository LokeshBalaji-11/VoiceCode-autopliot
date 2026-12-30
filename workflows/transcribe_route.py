import os
import tempfile

from fastapi import APIRouter, File, HTTPException, UploadFile

from services.transcription import check_assemblyai_availability, transcribe_audio_file

MAX_AUDIO_BYTES = 15 * 1024 * 1024  # 15 MB
ALLOWED_SUFFIXES = {".webm", ".wav", ".mp3", ".m4a", ".ogg", ".flac", ".mp4"}

router = APIRouter()


@router.get("/api/status/assemblyai")
def assemblyai_status():
    return check_assemblyai_availability()


@router.post("/api/transcribe")
def transcribe(audio: UploadFile = File(...)):
    raw_suffix = os.path.splitext(audio.filename or "")[1].lower()
    suffix = raw_suffix if raw_suffix in ALLOWED_SUFFIXES else ".webm"
    data = audio.file.read(MAX_AUDIO_BYTES + 1)
    if len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Audio clip is too large (max 15 MB).")
    if not data:
        raise HTTPException(status_code=400, detail="Audio clip is empty.")
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(data)
        path = tmp.name
    try:
        return transcribe_audio_file(path)
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except Exception:
        raise HTTPException(status_code=502, detail="Transcription failed. Falling back to browser speech.")
    finally:
        try:
            os.remove(path)
        except OSError:
            pass