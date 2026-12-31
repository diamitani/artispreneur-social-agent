"""Post one Academy Short to TikTok per slot (11:00, 15:00, 20:00 Chicago), at most 3 a day.
Separate from the daily slots: own queue (data/shorts-queue.json) and log (state/shorts_posted.json)."""
import json, os, subprocess, sys, time, urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import hosting
from agent.buffer import Buffer
from agent.main import load_cfg

SLOTS, WINDOW_H = (11, 15, 20), 3
LOG = Path('state/shorts_posted.json')

def status(post_id):
    q = 'query P($input: PostInput!) { post(input: $input) { id status sentAt dueAt externalLink error { message } } }'
    print('STATUS', json.dumps(Buffer(load_cfg()).gql(q, {'input': {'id': post_id}})))

def main():
    if os.environ.get('STATUS_ID'):
        return status(os.environ['STATUS_ID'])
    force = os.environ.get('FORCE') == 'true'
    now = datetime.now(ZoneInfo('America/Chicago'))
    log = json.loads(LOG.read_text()) if LOG.exists() else []
    day = now.date().isoformat()
    done = {e['slot'] for e in log if e['date'] == day}
    if force:
        slot = 'manual-' + now.strftime('%H%M')
    else:
        due = [h for h in SLOTS if h <= now.hour < h + WINDOW_H and str(h) not in done]
        if not due or len(done) >= 3:
            print('nothing due'); return
        slot = str(due[0])
    used = {e['n'] for e in log}
    item = next((q for q in json.loads(Path('data/shorts-queue.json').read_text()) if q['n'] not in used), None)
    if not item:
        print('queue finished'); return
    cfg = load_cfg()
    path = Path('out') / f"short-{item['n']:03d}.mp4"
    path.parent.mkdir(exist_ok=True)
    src = path.with_suffix('.src.mp4')
    urllib.request.urlretrieve(item['url'], src)
    # TikTok rejects the 10 fps renders: needs 23-60 fps.
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(src), '-r', '30', '-c:v', 'libx264', '-preset', 'veryfast',
                    '-pix_fmt', 'yuv420p', '-c:a', 'copy', '-movflags', '+faststart', str(path)], check=True)
    media = hosting.host_media([path], f"shorts30/{item['n']:03d}-{now:%Y%m%d%H%M}", cfg['buffer'].get('media_branch', 'media'))
    # The CDN can take a while to serve a fresh file; Buffer rejects a URL it cannot read yet.
    for attempt in range(8):
        time.sleep(30)
        try:
            post = Buffer(cfg).create_post('tiktok', 'video', item['caption'], media, '')
            break
        except Exception as e:
            if 'could not be read' not in str(e) or attempt == 7:
                raise
            print('media not readable yet, retrying')
    log.append({'n': item['n'], 'date': day, 'slot': slot, 'buffer_id': post['id'],
                'status': post.get('status'), 'posted_at': now.isoformat(timespec='seconds')})
    LOG.write_text(json.dumps(log, indent=1))
    print('posted short', item['n'], post['id'], post.get('status'))

if __name__ == '__main__':
    main()
