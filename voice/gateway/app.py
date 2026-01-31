import os
import subprocess
import uuid
from pathlib import Path

import httpx
from fastapi import FastAPI, File, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

# ---- config ----
WHISPER_URL = os.environ.get("WHISPER_URL", "http://127.0.0.1:8082")  # whisper.cpp server
PIPER_BIN = os.environ.get("PIPER_BIN", "/usr/local/bin/piper-tts")
PIPER_MODEL = Path(os.environ.get("PIPER_MODEL", "/opt/red/voice/voices/en_US-ryan-high.onnx"))
RED_CHAT_URL = os.environ.get("RED_CHAT_URL", "")  # optional: your Red core chat endpoint
TMP = Path(os.environ.get("RED_VOICE_TMP", "/opt/red/voice/tmp"))
TMP.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Red Voice Gateway", version="0.1.0")


@app.get("/talk", response_class=HTMLResponse)
def talk_page():
    return """
<!doctype html>
<html>
<head>
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Red Talk</title>
  <style>
    body { font-family: -apple-system, system-ui, sans-serif; padding: 18px; }
    button { font-size: 20px; padding: 14px 18px; border-radius: 12px; }
    #log { margin-top: 14px; white-space: pre-wrap; }
  </style>
</head>
<body>
  <h2>Red Talk (local)</h2>
  <button id="btn">Hold to talk</button>
  <div id="log"></div>
  <audio id="player" controls autoplay></audio>

<script>
const btn = document.getElementById('btn');
const log = document.getElementById('log');
const player = document.getElementById('player');

let mediaRecorder, chunks = [];

function setLog(s){ log.textContent = s; }

async function startRec(){
  chunks = [];
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  // Safari iOS supports audio/webm in recent versions; if it fails, we’ll swap to audio/mp4.
  mediaRecorder = new MediaRecorder(stream, { mimeType: 'audio/mp4' });
  mediaRecorder.ondataavailable = e => chunks.push(e.data);
  mediaRecorder.onstop = async () => {
    setLog("Sending audio to Red...");
    const blob = new Blob(chunks, { type: 'audio/mp4' });
    const fd = new FormData();
    fd.append('audio', blob, 'audio.mp4');

    const resp = await fetch('/converse', { method: 'POST', body: fd });
    const transcript = resp.headers.get('X-Transcript') || '';
    setLog("You said:\\n" + transcript + "\\n\\nRed is responding...");

    const audioBuf = await resp.arrayBuffer();
    const audioBlob = new Blob([audioBuf], { type: resp.headers.get('Content-Type') || 'audio/mpeg' });
    player.src = URL.createObjectURL(audioBlob);
  };

  mediaRecorder.start();
  setLog("Recording... (release to send)");
}

function stopRec(){
  if (!mediaRecorder) return;
  mediaRecorder.stop();
  mediaRecorder.stream.getTracks().forEach(t => t.stop());
}

btn.addEventListener('touchstart', (e)=>{ e.preventDefault(); startRec(); });
btn.addEventListener('touchend', (e)=>{ e.preventDefault(); stopRec(); });
btn.addEventListener('mousedown', ()=> startRec());
btn.addEventListener('mouseup', ()=> stopRec());
</script>
</body>
</html>
"""


async def whisper_transcribe(input_audio: Path) -> str:
    # Convert whatever iPhone sends into 16k mono wav for whisper reliability
    wav = TMP / f"{uuid.uuid4()}.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(input_audio), "-ac", "1", "-ar", "16000", str(wav)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )

    async with httpx.AsyncClient(timeout=180) as client:
        with wav.open("rb") as f:
            r = await client.post(f"{WHISPER_URL}/inference", files={"file": ("audio.wav", f, "audio/wav")})
        r.raise_for_status()
        data = r.json()
        return (data.get("text") or "").strip()


async def red_respond(user_text: str) -> str:
    if RED_CHAT_URL:
        async with httpx.AsyncClient(timeout=180) as client:
            r = await client.post(RED_CHAT_URL, json={"text": user_text})
        r.raise_for_status()
        data = r.json()
        return (data.get("text") or "").strip()

    return f"I heard: {user_text}. I am running fully local. What do you want next?"


def piper_tts(text: str) -> Path:
    wav = TMP / f"{uuid.uuid4()}.wav"
    subprocess.run(
        [PIPER_BIN, "--model", str(PIPER_MODEL), "--output_file", str(wav)],
        input=text.encode("utf-8"),
        check=True
    )

    mp3 = TMP / f"{uuid.uuid4()}.mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(wav), "-codec:a", "libmp3lame", "-q:a", "4", str(mp3)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    return mp3


@app.post("/converse")
async def converse(audio: UploadFile = File(...)):
    in_path = TMP / f"{uuid.uuid4()}_{audio.filename or 'audio.webm'}"
    with in_path.open("wb") as f:
        f.write(await audio.read())

    transcript = await whisper_transcribe(in_path)
    reply_text = await red_respond(transcript)
    out_mp3 = piper_tts(reply_text)

    headers = {"X-Transcript": transcript}
    return FileResponse(out_mp3, media_type="audio/mpeg", filename="red.mp3", headers=headers)


@app.get("/health")
def health():
    return JSONResponse({"ok": True})
