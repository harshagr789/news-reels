"""Picture quality: sharp sources for a 1080x1920 frame.

A vertical reel needs a landscape source 1920 px tall to fill the frame at its native size, so 1080p clips are
enlarged 1.8x and the 1200x675 social-card photos news pages expose 2.8x. This module
- finds bigger versions of web photos (CDN size parameters, size tokens in paths, uncropped "free" renditions,
  Wikimedia thumbnails) and accepts one only when it is the same picture with real extra detail (never a
  server-side enlargement of the small one),
- holds the yt-dlp format choice and encoder settings for clips (up to 4K, a near-lossless re-encode at the cut
  points instead of ffmpeg's default CRF 23), and
- rates every media item good / low / poor, so the media agent keeps searching (low items count less as shot
  units), the planners prefer sharper items and QC warns when soft pictures reach the screen.
"""
from __future__ import annotations

import io
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from .config import load_settings
from .ytdl_helper import CUT_ENCODE

W, H = 1080, 1920
TIERS = ("good", "low", "poor")
TIER_WEIGHT = {"good": 1.0, "low": 0.5, "poor": 0.25}
IMG_EXT = r"\.(?:jpe?g|png|webp|avif)"
SIZE_KEYS = {"w", "width", "h", "height", "resize", "fit", "size", "imwidth", "imheight", "im", "downsize",
             "dpr", "crop", "enlarge", "ar", "mode", "ogimage", "tr", "itok"}


def qcfg(key: str, default=None):
    return load_settings().get(f"media.quality.{key}", default)


# ------------------------------------------------------------------ video
def video_format(min_short: int = 0) -> str:
    """yt-dlp -f: best video + best audio (or the best single file); with `min_short`, only formats whose shorter
    side is at least that (both width and height), so a client that offers only a 360p fallback fails with
    "Requested format is not available" and the next client / cookies are tried instead of saving it."""
    if not min_short:
        return "bv*+ba/b"
    f = f"[height>=?{int(min_short)}][width>=?{int(min_short)}]"  # ?: formats of unknown size are not refused
    return f"bv*{f}+ba/b{f}"


def video_sort(max_height: int) -> str:
    """yt-dlp -S: the largest resolution up to `max_height` (yt-dlp's `res` is the shorter side, so a vertical
    1080x1920 Short is 1080p), SDR before HDR (the cut is re-encoded to 8-bit H.264 without tone mapping), then
    up to 30 fps (the reel renders at 30: a 60 fps 4K cut only doubles size and decoding). The codec is left to
    quality order (AV1/VP9 beat YouTube's H.264 at the same size): the cut is re-encoded to H.264 anyway."""
    return f"res:{int(max_height)},hdr:sdr,fps:30"


def cut_encode() -> list[str]:
    """ffmpeg output options for a section download (yt-dlp re-encodes at the cut points; its default is libx264
    CRF 23, which visibly softens footage that the 9:16 crop then enlarges)."""
    s = load_settings()
    crf, preset = s.get("footage.crf"), s.get("footage.preset")
    out = list(CUT_ENCODE)
    if crf is not None:
        out[out.index("-crf") + 1] = str(crf)
    if preset:
        out[out.index("-preset") + 1] = str(preset)
    return out


# ------------------------------------------------------------------ quality tiers
def _size(m: dict) -> tuple[int, int]:
    w, h = (m.get("px") or [m.get("width") or 0, m.get("height") or 0])[:2]
    return int(w or 0), int(h or 0)


def fill_upscale(w: int, h: int, box: list | None = None) -> float:
    """How much a cover crop to 1080x1920 enlarges a w x h source (its `box` part)."""
    b = box if box and len(box) == 4 and box[2] > box[0] and box[3] > box[1] else [0, 0, 1, 1]
    return max(W / (w * (b[2] - b[0])), H / (h * (b[3] - b[1])))


def item_quality(m: dict) -> dict:
    """{'tier': good|low|poor, 'size', 'fill', 'why'} for a media item; {} when its size is unknown.
    Photos and clips: poor below `poor_short_px` on the short side; low below `min_short_px`, or when filling
    the 9:16 frame would enlarge them more than render.max_upscale (they are shown whole on a blurred copy then),
    or (clips) when the bitrate is starved. Screenshots/charts are always shown whole: only their width counts."""
    w, h = _size(m)
    if not (w and h):
        return {}
    s = load_settings()
    cap = float(s.get("render.max_upscale", 2.5))
    good, poor = int(qcfg("min_short_px", 720)), int(qcfg("poor_short_px", 480))
    short = min(w, h)
    fill = fill_upscale(w, h, m.get("box"))
    tier, why = "good", []

    def worse(t: str, reason: str):
        nonlocal tier
        if TIERS.index(t) > TIERS.index(tier):
            tier = t
        why.append(reason)

    if m.get("graphic"):
        enlarge = W / w
        if enlarge > cap or short < poor:
            worse("poor", f"{w}x{h} is too small to read")
        elif enlarge > 1.5:
            worse("low", f"{w}px wide: enlarged {enlarge:.1f}x even when shown whole")
    else:
        if short < poor:
            worse("poor", f"{w}x{h} is thumbnail-sized")
        elif short < good:
            worse("low", f"{w}x{h}: short side under {good}px")
        if fill > cap:
            worse("low", f"filling the 9:16 frame would enlarge it {fill:.1f}x")
    kbps, fps = m.get("kbps"), m.get("fps") or 30
    if m.get("kind") == "clip" and kbps:
        bpp = float(kbps) * 1000 / (w * h * float(fps))
        if bpp < float(qcfg("min_bits_per_pixel", 0.004)):
            worse("low", f"starved bitrate ({int(kbps)} kbps at {w}x{h})")
    return {"tier": tier, "size": f"{w}x{h}", "fill": round(fill, 2), "why": "; ".join(why)}


def quality_of(m: dict) -> dict:
    return m.get("quality") if isinstance(m.get("quality"), dict) else item_quality(m)


def tier(m: dict) -> str | None:
    """The item's tier; the media checker's `low_quality` label (blurry, blocky, upscaled) makes a good one low."""
    t = quality_of(m).get("tier")
    if "low_quality" in ((m.get("check") or {}).get("problems") or []) and t in (None, "good"):
        return "low"
    return t


def weight(m: dict) -> float:
    """Share of a shot unit an item is worth: a low-resolution item half, a thumbnail a quarter."""
    return TIER_WEIGHT.get(tier(m) or "good", 1.0)


def rank(m: dict) -> int:
    """2 good (or unknown), 1 low, 0 poor - for sort keys that prefer sharper items."""
    return {"good": 2, "low": 1, "poor": 0}.get(tier(m) or "good", 2)


# ------------------------------------------------------------------ bigger versions of web photos
def _setq(u, params: list[tuple[str, str]]) -> str:
    return urlunsplit(u._replace(query=urlencode(params)))


def _scaled(w: int, h: int, long_side: int = 3840) -> tuple[int, int]:
    k = long_side / max(w, h)
    return round(w * k), round(h * k)


def upgrade_candidates(url: str, size: tuple[int, int] | None = None) -> list[str]:
    """Likely URLs of a bigger rendition of the same photo, best first. Nothing here is trusted: every candidate
    is downloaded and checked by `verify_upgrade`."""
    if not url or not url.startswith("http"):
        return []
    u = urlsplit(url)
    host, path = u.netloc.lower(), u.path
    q = parse_qsl(u.query, keep_blank_values=True)
    out: list[str] = []

    def add(x: str):
        if x and x != url and x not in out:
            out.append(x)

    # image proxies (Next.js /_next/image, Brightspot dims, ...) carry the original in a url= parameter
    for k, v in q:
        if k.lower() in ("url", "src", "image") and re.match(r"https?://|/", v):
            add(urljoin(url, v))
    # Wikimedia thumbnails -> bigger standard thumbnail sizes, then the original file
    m = re.match(r"^/wikipedia/([^/]+)/thumb/(\w/\w\w/[^/]+)/(\d+)px-([^/]+)$", path)
    if "wikimedia.org" in host and m:
        proj, orig, cur, name = m.group(1), m.group(2), int(m.group(3)), m.group(4)
        for px in (3840, 2560, 1920):
            if px > cur:
                add(f"https://{u.netloc}/wikipedia/{proj}/thumb/{orig}/{px}px-{name}")
        add(f"https://upload.wikimedia.org/wikipedia/{proj}/{orig}")
    # The Hindu group (thgim): LANDSCAPE/SQUARE/PORTRAIT crops of 1200 max -> the uncropped FREE_1200
    if host.endswith("thgim.com"):
        add(urlunsplit(u._replace(path=re.sub(r"/alternates/[A-Z]+_\d+/", "/alternates/FREE_1200/", path))))
    # Hindustan Times / Mint: /ht-img/img/2026/11/26/550x309/name -> 1600x900
    if re.search(r"/(?:ht-img|lm-img)/img/\d{4}/\d\d/\d\d/\d+x\d+/", path):
        add(urlunsplit(u._replace(path=re.sub(r"(/img/\d{4}/\d\d/\d\d/)\d+x\d+/", r"\g<1>1600x900/", path))))
    # Times of India / Economic Times thumbs: /thumb/msid-1,width-400,height-225,.../x.jpg
    mw = re.search(r"width-(\d+),height-(\d+)", path)
    if mw and "/thumb/" in path:
        nw, nh = _scaled(int(mw.group(1)), int(mw.group(2)), 1920)
        add(urlunsplit(u._replace(path=path.replace(mw.group(0), f"width-{nw},height-{nh}"))))
    # Apple: name_large.jpg -> name_large_2x.jpg
    ma = re.search(r"_(small|medium|large)(" + IMG_EXT + r")$", path)
    if "apple.com" in host and ma:
        add(urlunsplit(u._replace(path=path[:ma.start()] + f"_{ma.group(1)}_2x{ma.group(2)}")))
        add(urlunsplit(u._replace(path=path[:ma.start()] + f"_large_2x{ma.group(2)}")))
    # Etsy: il_794xN -> il_fullxfull ; Twitter/X: name=orig
    if "etsystatic.com" in host:
        add(urlunsplit(u._replace(path=re.sub(r"/il_\d+x[\dN]+\.", "/il_fullxfull.", path))))
    if host == "pbs.twimg.com":
        rest = [(k, v) for k, v in q if k not in ("name", "format")]
        fmt = dict(q).get("format", "jpg")
        for f in dict.fromkeys(["jpg" if fmt == "webp" else fmt, "png"]):
            add(_setq(u, rest + [("format", f), ("name", "orig")]))
    # Drupal image styles: /sites/default/files/styles/<style>/public/x.jpg(.webp) -> /sites/default/files/x.jpg
    if "/styles/" in path and "/public/" in path:
        p2 = re.sub(r"/styles/[^/]+/public/", "/", path)
        p2 = re.sub(r"(" + IMG_EXT + r")\.webp$", r"\1", p2, flags=re.I)
        add(urlunsplit(u._replace(path=p2, query=urlencode([(k, v) for k, v in q if k != "itok"]))))
    # a size token equal to the photo's own size in the path: /1080x608/ (Cricbuzz), -1200x675.jpg (WordPress,
    # News18), 1200-630 (Rediff) -> a bigger size, or no size at all (the original upload)
    if size and all(size):
        w, h = size
        nw, nh = _scaled(w, h, 1920)
        for sep in ("x", "-", "_"):
            tok = f"{w}{sep}{h}"
            if tok not in path:
                continue
            add(urlunsplit(u._replace(path=path.replace(f"/{tok}/", f"/{nw}{sep}{nh}/"))))
            add(urlunsplit(u._replace(path=re.sub(rf"/{tok}/", "/", path))))
            add(urlunsplit(u._replace(path=re.sub(rf"[-_]{tok}(?=" + IMG_EXT + r"$)", "", path, flags=re.I))))
    # WordPress size suffix: name-1024x683.jpg -> name.jpg
    if re.search(r"-\d{2,4}x\d{2,4}" + IMG_EXT + r"$", path, re.I):
        add(urlunsplit(u._replace(path=re.sub(r"-\d{2,4}x\d{2,4}(?=" + IMG_EXT + r"$)", "", path, flags=re.I))))
    # resize parameters: ask for 3840 px (CDNs cap at the original), then drop every sizing/cropping parameter
    sized = [(k, v) for k, v in q if k.lower() in SIZE_KEYS]
    if sized:
        wkey = next((k for k, v in q if k.lower() in ("w", "width", "imwidth") and v.isdigit()), None)
        if wkey:
            cur = int(dict(q)[wkey])
            hkey = next((k for k, v in q if k.lower() in ("h", "height", "imheight") and v.isdigit()), None)
            big = [(k, v) for k, v in q if k.lower() not in ("enlarge", "dpr")]
            k = 3840 / max(1, cur)
            if k > 1.15:
                big = [(kk, str(round(int(vv) * k)) if kk in (wkey, hkey) else vv) for kk, vv in big]
                big = [(kk, "90" if kk.lower() in ("q", "quality") and vv.isdigit() and int(vv) < 90 else vv)
                       for kk, vv in big]
                add(_setq(u, big))
        sz = next((v for k, v in q if k.lower() == "size" and re.fullmatch(r"\d+:\d+", v)), None)
        if sz:  # India Today (tosshub): size=1200:675
            a, b = (int(x) for x in sz.split(":"))
            nw, nh = _scaled(a, b, 1920)
            add(_setq(u, [(k, f"{nw}:{nh}" if k.lower() == "size" else v) for k, v in q]))
        add(_setq(u, [(k, v) for k, v in q if k.lower() not in SIZE_KEYS | {"q", "quality", "auto", "cs", "fm"}]))
    elif ("tosshub.com" in host or "assettype.com" in host) and size and all(size):
        if "tosshub.com" in host:
            nw, nh = _scaled(size[0], size[1], 1920)
            add(_setq(u, q + [("size", f"{nw}:{nh}")]))
        else:
            add(_setq(u, q + [("w", "3840")]))
    return out


def _gray(im, max_w: int | None = None):
    import numpy as np
    from PIL import Image
    g = im.convert("L")
    if max_w and g.width > max_w:
        g = g.resize((max_w, max(1, round(g.height * max_w / g.width))), Image.LANCZOS)
    return np.asarray(g, dtype=np.float32)


def _locate(base, cand) -> tuple[float, tuple[float, float, float, float]]:
    """Where the base picture sits inside the candidate (it may be a crop of it): (match score -1..1, box in
    0-1 candidate coordinates)."""
    import cv2
    import numpy as np
    bw, bh = base.size
    cw, ch = cand.size
    work = 320
    k = work / bw
    b = _gray(base.resize((work, max(8, round(bh * k)))))
    if abs(bw / bh - cw / ch) / (bw / bh) < 0.03:
        c = _gray(cand.resize(b.shape[::-1]))
        score = float(cv2.matchTemplate(c, b, cv2.TM_CCOEFF_NORMED).max())
        return score, (0.0, 0.0, 1.0, 1.0)
    if bw / bh > cw / ch:  # the base is a wider (horizontal) strip of the candidate
        s = b.shape[1] / cw
    else:
        s = b.shape[0] / ch
    c = _gray(cand.resize((max(b.shape[1], round(cw * s)), max(b.shape[0], round(ch * s)))))
    res = cv2.matchTemplate(c, b, cv2.TM_CCOEFF_NORMED)
    _, score, _, (x, y) = cv2.minMaxLoc(res)
    box = (x / c.shape[1], y / c.shape[0], (x + b.shape[1]) / c.shape[1], (y + b.shape[0]) / c.shape[0])
    return float(np.clip(score, -1, 1)), box


def _detail(im, f: float) -> float:
    """Mean high-frequency energy lost when the picture is shrunk by f and enlarged back."""
    import numpy as np
    from PIL import Image
    g = im.convert("L")
    w, h = g.size
    small = g.resize((max(8, round(w / f)), max(8, round(h / f))), Image.LANCZOS)
    back = np.asarray(small.resize((w, h), Image.BICUBIC), dtype=np.float32)
    return float(np.mean(np.abs(np.asarray(g, dtype=np.float32) - back)))


def verify_upgrade(base, cand, graphic: bool = False) -> tuple[bool, str]:
    """Whether `cand` (PIL) is a better source than `base`: the same picture (base may be a crop of it), filling
    the 9:16 frame with clearly less enlargement (or, for graphics, wider), and - when it is bigger than the base
    - with real extra detail rather than the CDN's own enlargement of the small file."""
    from PIL import Image
    bw, bh = base.size
    cw, ch = cand.size
    gain = (cw / bw) if graphic else fill_upscale(bw, bh) / fill_upscale(cw, ch)
    if gain < float(qcfg("upgrade_min_gain", 1.15)):
        return False, f"not bigger ({cw}x{ch} vs {bw}x{bh})"
    score, box = _locate(base, cand)
    if score < float(qcfg("upgrade_min_match", 0.85)):
        return False, f"a different picture (match {score:.2f})"
    region = cand.crop((round(box[0] * cw), round(box[1] * ch), round(box[2] * cw), round(box[3] * ch)))
    f = region.width / bw
    if f >= 1.15:
        fake = base.resize(region.size, Image.LANCZOS)
        real = _detail(region, f) / max(1e-3, _detail(fake, f))
        if real < float(qcfg("upgrade_min_detail", 1.3)):
            return False, f"an enlargement of the small file (detail {real:.2f})"
    return True, f"{cw}x{ch} (was {bw}x{bh})"


def _open(data: bytes):
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(data))
    im.load()
    fmt = im.format
    t = ImageOps.exif_transpose(im)
    t.format = fmt if t is im else None  # a rotated copy must be re-encoded
    return t


def upgrade_image(url: str, data: bytes, get, graphic: bool = False, log=None) -> dict | None:
    """Try the bigger renditions of a downloaded photo; the first one that passes `verify_upgrade` wins.
    Returns {'url', 'data', 'image', 'from', 'size'} or None."""
    base = _open(data)
    if min(base.size) >= int(qcfg("upgrade_below_px", 1440)):
        return None
    for cand in upgrade_candidates(url, base.size)[:int(qcfg("upgrade_tries", 8))]:
        try:
            cdata = get(cand)
            if not cdata or len(cdata) > 40_000_000:
                continue
            im = _open(cdata)
        except Exception:  # noqa: BLE001 - a candidate that does not exist is the usual case
            continue
        ok, why = verify_upgrade(base, im, graphic)
        if log:
            log(f"  {'upgrade' if ok else 'skip'} {cand[:120]}: {why}")
        if ok:
            return {"url": cand, "data": cdata, "image": im, "from": list(base.size), "size": list(im.size)}
    return None


def save_image(im, data: bytes | None, path: Path) -> tuple[int, int]:
    """Write a photo at `path` in the format its extension says, scaled down to media.quality.max_photo_px on the
    long side. A JPEG that needs no change is written byte for byte (no second compression)."""
    from PIL import Image
    cap = int(qcfg("max_photo_px", 3840))
    if max(im.size) > cap:
        k = cap / max(im.size)
        im, data = im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS), None
    ext = path.suffix.lower()
    if ext == ".png":
        im.save(path, "PNG")
    elif data is not None and getattr(im, "format", None) == "JPEG" and im.mode in ("RGB", "L"):
        path.write_bytes(data)
    else:
        im.convert("RGB").save(path, "JPEG", quality=93)
    return im.size


def _story_get(page: str):
    from .footage import _get
    return lambda u: _get(u, referer=page, raw=True).content


def upgrade_story_photos(story, log=print, get=None) -> dict:
    """Replace each small photo in the story's media with a verified bigger rendition (same path, so labels and
    ids stay). Tried photos are remembered in media/upgrades.json; `media_index` reads the new sizes from it."""
    from .footage import extra_txn, load_extra
    from .media import media_index
    from .util import now_iso, read_json, write_json
    if not qcfg("upgrade_photos", True):
        return {"tried": 0, "upgraded": []}
    side = story.p("media", "upgrades.json")
    done = read_json(side, {}) or {}
    tried, ups = 0, []
    for it in media_index(story):
        p = story.p(it["path"])
        if it["kind"] != "image" or it.get("blocked") or it["path"] in done or not p.exists():
            continue
        url = it.get("image_url") or it.get("source_url") or ""
        page = it.get("page") or ""
        if it["id"].startswith("x"):
            x = next((e for e in load_extra(story).get("items", []) if e.get("id") == it["id"]), {})
            url, page = x.get("image_url") or url, x.get("source_url") or page
        tried += 1
        rec = {"url": url, "at": now_iso()}
        try:
            res = upgrade_image(url, p.read_bytes(), get or _story_get(page), bool(it.get("graphic")), log=log)
        except Exception as e:  # noqa: BLE001 - an upgrade is an enhancement, never a failure
            res, rec["error"] = None, str(e)[:160]
        if res:
            size = save_image(res["image"], res["data"], p)
            rec.update({"to": res["url"], "from_size": res["from"], "size": list(size)})
            ups.append(f"{it['id']} {res['from'][0]}x{res['from'][1]} -> {size[0]}x{size[1]}")
            if it["id"].startswith("x"):
                with extra_txn(story) as data:
                    for e in data["items"]:
                        if e.get("id") == it["id"]:
                            e.update(width=size[0], height=size[1], image_url_hq=res["url"],
                                     upgraded_from=f"{res['from'][0]}x{res['from'][1]}")
        done[it["path"]] = rec
        write_json(side, done)
    if ups:
        log(f"photo upgrades: {', '.join(ups)}")
    return {"tried": tried, "upgraded": ups}


def apply_upgrades(story, items: list[dict]) -> None:
    """Sizes of photos replaced by `upgrade_story_photos` (news-media-agent's records keep the old size)."""
    from .util import read_json
    done = read_json(story.p("media", "upgrades.json"), {}) or {}
    for it in items:
        rec = done.get(it["path"]) or {}
        if rec.get("size"):
            it["width"], it["height"] = rec["size"]
            it["upgraded_from"] = "x".join(str(v) for v in rec.get("from_size") or [])
