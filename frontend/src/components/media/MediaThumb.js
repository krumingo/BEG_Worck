// RC90 WP-10 — a protected file shown by its server row: the bytes come with the session
// (GET /media/file/... with the token), never a public URL. A PDF shows an icon.
import { useEffect, useState } from "react";
import { FileText, ImageOff } from "lucide-react";
import { fetchObjectUrl, isImage } from "./mediaApi";

export default function MediaThumb({ item, className = "h-24 w-24", alt = "" }) {
  const [src, setSrc] = useState(null);
  const [failed, setFailed] = useState(false);
  const image = isImage(item);
  const url = item && item.url;
  useEffect(() => {
    let live = true;
    let made = null;
    setSrc(null);
    setFailed(false);
    if (!image || !url) return undefined;
    fetchObjectUrl(url)
      .then((u) => { made = u; if (live) setSrc(u); else URL.revokeObjectURL(u); })
      .catch(() => live && setFailed(true));
    return () => { live = false; if (made) URL.revokeObjectURL(made); };
  }, [image, url]);
  const box = `${className} rounded-lg border border-border bg-muted flex items-center justify-center overflow-hidden`;
  if (!image) {
    return <div className={box} data-testid="media-thumb-file"><FileText className="h-8 w-8 text-muted-foreground" /></div>;
  }
  if (failed) {
    return <div className={box} data-testid="media-thumb-failed"><ImageOff className="h-6 w-6 text-muted-foreground" /></div>;
  }
  return (
    <div className={box} data-testid="media-thumb">
      {src ? <img src={src} alt={alt || (item && item.filename) || ""} className="h-full w-full object-cover" /> : null}
    </div>
  );
}
