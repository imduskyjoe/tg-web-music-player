import asyncio
import os
import json
from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
import yt_dlp
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import Application, CommandHandler, ContextTypes

BOT_TOKEN = os.environ.get("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
WEBAPP_URL = os.environ.get("WEBAPP_URL", "https://your-app.up.railway.app")

# In-memory room state (queue & current track)
state = {
    "queue": [],       # list of {id, title, duration, url, thumbnail, added_by}
    "current": None,   # currently playing track dict
    "is_playing": False,
}

clients: list[WebSocket] = []


async def broadcast():
    if not clients:
        return
    payload = json.dumps({"type": "state", "data": state})
    dead = []
    for ws in clients:
        try:
            await ws.send_text(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        clients.remove(ws)


def extract_audio_info(query: str):
    """Uses yt-dlp to search YouTube or parse a URL and return a direct audio stream."""
    ydl_opts = {
        "format": "bestaudio/best",
        "noplaylist": True,
        "quiet": True,
        "default_search": "ytsearch1",
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(query, download=False)
        if "entries" in info:
            if not info["entries"]:
                return None
            info = info["entries"][0]
        return {
            "id": info.get("id"),
            "title": info.get("title", "Unknown Title"),
            "duration": info.get("duration", 0),
            "url": info.get("url"),
            "thumbnail": info.get("thumbnail", ""),
        }


# --- Telegram Bot Setup ---
tg_app = Application.builder().token(BOT_TOKEN).build() if BOT_TOKEN != "YOUR_BOT_TOKEN_HERE" else None


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("Open Music Player", web_app=WebAppInfo(url=WEBAPP_URL))]
    ])
    await update.message.reply_text(
        "Tap below to open the web-based music player and join the queue.",
        reply_markup=keyboard,
    )


if tg_app:
    tg_app.add_handler(CommandHandler("start", start_cmd))
    tg_app.add_handler(CommandHandler("music", start_cmd))


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Start Telegram bot polling in the background if configured
    if tg_app:
        await tg_app.initialize()
        await tg_app.start()
        await tg_app.updater.start_polling(drop_pending_updates=True)
    yield
    if tg_app:
        await tg_app.updater.stop()
        await tg_app.stop()
        await tg_app.shutdown()


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
async def index():
    return FileResponse("static/index.html")


class AddTrackRequest(BaseModel):
    query: str
    added_by: str = "Listener"


@app.post("/api/add")
async def add_track(req: AddTrackRequest):
    query = req.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Query cannot be empty")
    track = await asyncio.to_thread(extract_audio_info, query)
    if not track:
        raise HTTPException(status_code=404, detail="Track not found")
    track["added_by"] = req.added_by

    if state["current"] is None:
        state["current"] = track
        state["is_playing"] = True
    else:
        state["queue"].append(track)

    await broadcast()
    return {"ok": True, "track": track}


@app.post("/api/skip")
async def skip_track():
    if state["queue"]:
        state["current"] = state["queue"].pop(0)
        state["is_playing"] = True
    else:
        state["current"] = None
        state["is_playing"] = False
    await broadcast()
    return {"ok": True}


@app.post("/api/toggle")
async def toggle_play():
    if state["current"] is not None:
        state["is_playing"] = not state["is_playing"]
        await broadcast()
    return {"ok": True, "is_playing": state["is_playing"]}


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    clients.append(ws)
    await ws.send_text(json.dumps({"type": "state", "data": state}))
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        if ws in clients:
            clients.remove(ws)
