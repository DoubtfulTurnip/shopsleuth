"""Owner-only small raster previews of directly observed alternative products."""
import base64
import io
from PIL import Image, ImageStat
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor
from .fetch import fetch, normalise
from .identity_media import raster
from .redaction import redact_credentials

def _safe_fingerprint(raw):
    """Small whole-image comparison; no biometric or external image processing."""
    if not isinstance(raw,bytes) or not 0<len(raw)<=64*1024:
        return None
    try:
        with Image.open(io.BytesIO(raw),formats=["PNG"]) as im:
            if not (1<=im.width<=144 and 1<=im.height<=144):
                return None
            rgb=Image.new("RGB",im.size,"white")
            rgba=im.convert("RGBA")
            rgb.paste(rgba,mask=rgba.getchannel("A"))
            gray=rgb.convert("L")
            if ImageStat.Stat(gray).stddev[0]<12:
                return None  # blank placeholders are not useful matches
            reduced=list(gray.resize((9,8),Image.Resampling.LANCZOS).tobytes())
            bits=sum(int(reduced[y*9+x]>reduced[y*9+x+1])<<(y*8+x) for y in range(8) for x in range(8))
            colors=rgb.resize((8,8),Image.Resampling.LANCZOS).tobytes()
            palette=list(zip(colors[::3],colors[1::3],colors[2::3]))
            return bits,palette,im.width/im.height
    except (ValueError,OSError):
        return None


def similar_image(first,second):
    left,right=_safe_fingerprint(first),_safe_fingerprint(second)
    if not left or not right:
        return False
    a,b,ratio=left; c,d,other=right
    difference=sum(abs(x-y) for one,two in zip(b,d) for x,y in zip(one,two))/(64*3)
    return abs(ratio-other)/max(ratio,other)<=.12 and (a^c).bit_count()<=3 and difference<=12


def attach(rows, blocked, settings, *, limit=3, original=None):
    from . import research
    candidates=[]
    media_rows=([original] if original else [])+list(rows)
    for row in media_rows:
        image=row.pop("_image_url", None)
        if not isinstance(image,str) or len(image)>1024 or redact_credentials(image,settings)!=image:
            continue
        try:
            listing=urlsplit(row["url"])
            target=urlsplit(image)
            if (target.scheme!="https" or not research.safe_public_url(image)
                or not target.hostname or not listing.hostname or research.publisher(research.hostname(image))!=research.publisher(research.hostname(row["url"])) or not target.path.lower().endswith((".png",".jpg",".jpeg",".webp"))):
                continue
            image=normalise(image,blocked)
            candidates.append((row,image))
        except (ValueError,TypeError,KeyError):
            continue
    # Fetch only bounded same-publisher image URLs from verified listing metadata.
    # No redirects, cookies, credentials, third-party pixels or browser requests.
    def read(link):
        try:
            final,raw=fetch(link,blocked,allowed_types=("image/png","image/jpeg","image/webp"),read_seconds=2,allow_redirects=False)
            if final!=link: return None
            png=raster(raw,size=144)
            if len(png)<=64*1024: return base64.b64encode(png).decode("ascii")
        except Exception:
            pass
        return None
    candidates.sort(key=lambda pair:(pair[0] is not original,not bool(pair[0].get("seller_review_context",{}).get("supported")),not bool(pair[0].get("listed_saving")),pair[0].get("region")!="local"))
    if len(candidates)==1 and candidates[0][0] is original:
        return []
    original_thumb=None
    matches=[]
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs=[(row,pool.submit(read,image)) for row,image in candidates[:limit]]
        for row,job in jobs:
            thumb=job.result()
            if not thumb:
                continue
            if row is original:
                original_thumb=base64.b64decode(thumb)
                continue  # do not persist or expose the original pixels/hash
            row["thumbnail"]=thumb
            if original_thumb is not None and similar_image(original_thumb,base64.b64decode(thumb)):
                row["similar_image"]=True
                matches.append(row["url"])
    return matches
