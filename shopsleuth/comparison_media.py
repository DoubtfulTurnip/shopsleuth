"""Owner-only small raster previews of directly observed alternative products."""
import base64
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor
from .fetch import fetch, normalise
from .identity_media import raster
from .redaction import redact_credentials

def attach(rows, blocked, settings, *, limit=3):
    from . import research
    candidates=[]
    for row in rows:
        image=row.pop("_image_url", None)
        if not isinstance(image,str) or len(image)>1024 or redact_credentials(image,settings)!=image:
            continue
        try:
            original=urlsplit(row["url"])
            target=urlsplit(image)
            if (target.scheme!="https" or not research.safe_public_url(image)
                or not target.hostname or not original.hostname or research.publisher(research.hostname(image))!=research.publisher(research.hostname(row["url"])) or not target.path.lower().endswith((".png",".jpg",".jpeg",".webp"))):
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
    candidates.sort(key=lambda pair:(not bool(pair[0].get("seller_review_context",{}).get("supported")),not bool(pair[0].get("listed_saving")),pair[0].get("region")!="local"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs=[(row,pool.submit(read,image)) for row,image in candidates[:limit]]
        for row,job in jobs:
            thumb=job.result()
            if thumb: row["thumbnail"]=thumb
