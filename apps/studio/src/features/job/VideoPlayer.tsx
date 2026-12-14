import { useEffect, useState } from "react";
import { AlertCircle } from "lucide-react";
import { api, ApiError } from "../../api/client";
import { useSettings } from "../../lib/settings";
import { Spinner } from "../../components/ui";

// Without an API key the download URL is played directly (progressive, Range
// requests). With one, fall back to an authenticated fetch into an object URL,
// because a native <video src> can't send X-API-Key.
export function VideoPlayer({ jobId }: { jobId: string }) {
  const direct = !useSettings().apiKey;
  const [url, setUrl] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [directError, setDirectError] = useState<string | null>(null);

  // <video> exposes no HTTP status: probe the same URL to explain a failure.
  async function explainDirectFailure() {
    const res = await fetch(api.downloadPath(jobId), { headers: { Range: "bytes=0-0" } }).catch(() => null);
    setDirectError(
      res?.status === 401
        ? "Clé API invalide ou manquante."
        : res?.status === 410
          ? "Vidéo purgée."
          : "Lecture impossible.",
    );
  }

  useEffect(() => setDirectError(null), [jobId, direct]);

  useEffect(() => {
    if (direct) return;
    let revoked = false;
    let objectUrl: string | null = null;
    setUrl(null);
    setError(null);
    api
      .fetchBlobUrl(api.downloadPath(jobId))
      .then((u) => {
        if (revoked) {
          URL.revokeObjectURL(u);
          return;
        }
        objectUrl = u;
        setUrl(u);
      })
      .catch((err) => {
        setError(err instanceof ApiError ? err.message : "Lecture impossible.");
      });
    return () => {
      revoked = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [jobId, direct]);

  const src = direct ? api.downloadPath(jobId) : url;
  const shownError = direct ? directError : error;

  return (
    <div className="relative aspect-video w-full overflow-hidden rounded-[var(--radius-card)] border border-border bg-ink">
      {shownError ? (
        <div className="flex size-full flex-col items-center justify-center gap-2 text-center text-sm text-white/80">
          <AlertCircle className="size-6 text-danger" />
          {shownError}
        </div>
      ) : src ? (
        <video src={src} controls autoPlay onError={direct ? () => void explainDirectFailure() : undefined} className="size-full" />
      ) : (
        <div className="flex size-full flex-col items-center justify-center gap-3 text-sm text-white/60">
          <Spinner className="text-white/60" />
          Chargement de la vidéo…
        </div>
      )}
    </div>
  );
}
