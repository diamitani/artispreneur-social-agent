"""ffmpeg helpers: 9:16 slideshow reels from cards, frame grabs, library clip prep."""
from __future__ import annotations
import subprocess
from pathlib import Path

FPS = 30


def run(cmd: list[str]):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {' '.join(cmd[:6])}...\n{r.stderr[-2000:]}")


def slideshow(images: list[Path], out: Path, seconds: list[float], xfade: float = 0.5) -> Path:
    """Vertical reel from 1080x1920 cards: slow push-in on each slide, crossfades, soft synth pad
    (generated, so there are no music-rights questions)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-v", "error"]
    for img, s in zip(images, seconds):
        cmd += ["-loop", "1", "-t", f"{s}", "-i", str(img)]
    total = sum(seconds) - xfade * (len(images) - 1)
    parts = []
    for i, s in enumerate(seconds):
        frames = int(s * FPS)
        parts.append(f"[{i}:v]scale=1620:2880,zoompan=z='min(zoom+0.0005,1.05)':x='iw/2-(iw/zoom/2)':"
                     f"y='ih/2-(ih/zoom/2)':d={frames}:s=1080x1920:fps={FPS},format=yuv420p,setsar=1[v{i}]")
    last, offset = "v0", 0.0
    for i in range(1, len(images)):
        offset += seconds[i - 1] - xfade
        parts.append(f"[{last}][v{i}]xfade=transition=fade:duration={xfade}:offset={offset:.3f}[x{i}]")
        last = f"x{i}"
    pad = (f"aevalsrc='0.05*sin(2*PI*110*t)+0.035*sin(2*PI*164.81*t)+0.03*sin(2*PI*220*t)+"
           f"0.02*sin(2*PI*277.18*t)*(0.6+0.4*sin(2*PI*0.25*t))':s=44100:d={total:.2f},"
           f"lowpass=f=1200,afade=t=in:d=1.2,afade=t=out:st={max(total - 1.5, 0):.2f}:d=1.5[a]")
    parts.append(pad)
    cmd += ["-filter_complex", ";".join(parts), "-map", f"[{last}]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "21", "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", "-t", f"{total:.2f}", str(out)]
    run(cmd)
    return out


def frame(video: Path, out: Path, at: float = 2.5) -> Path:
    run(["ffmpeg", "-y", "-v", "error", "-ss", str(at), "-i", str(video), "-frames:v", "1", str(out)])
    return out


def prep_clip(src: Path, out: Path, max_seconds: float | None = None) -> Path:
    """Copy a library render into the run folder (re-encode only if trimming)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    if max_seconds is None:
        out.write_bytes(src.read_bytes())
        return out
    run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-t", str(max_seconds), "-c:v", "libx264", "-crf", "20",
         "-c:a", "aac", "-movflags", "+faststart", str(out)])
    return out


def duration(video: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
                       capture_output=True, text=True)
    return float(r.stdout.strip() or 0)
