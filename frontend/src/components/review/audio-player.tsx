import * as React from "react";
import { Download, Loader2, Pause, Play } from "lucide-react";
import { cn } from "@/lib/utils";

const SPEEDS = [1, 1.25, 1.5, 2, 0.75];
const BARS = 48;

function clock(s: number): string {
  if (!Number.isFinite(s) || s < 0) return "00:00";
  const m = Math.floor(s / 60);
  return `${String(m).padStart(2, "0")}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
}

/**
 * Stable bar heights for the seek track, derived from the URL. These are a visual style only, not the
 * recording's real levels (the recording host doesn't allow cross-origin reads, so the audio can't be
 * analysed in the browser).
 */
function barHeights(seed: string): number[] {
  let h = 2166136261;
  for (let i = 0; i < seed.length; i++) h = Math.imul(h ^ seed.charCodeAt(i), 16777619);
  return Array.from({ length: BARS }, (_, i) => {
    h = Math.imul(h ^ (h >>> 13), 1274126177) + i;
    const r = ((h >>> 0) % 1000) / 1000;
    const envelope = 0.45 + 0.55 * Math.sin((Math.PI * (i + 1)) / (BARS + 1));
    return Math.max(0.18, Math.min(1, r * envelope + 0.12));
  });
}

export function AudioPlayer({ url }: { url: string }) {
  const ref = React.useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = React.useState(false);
  const [time, setTime] = React.useState(0);
  const [duration, setDuration] = React.useState(0);
  const [speed, setSpeed] = React.useState(1);
  const [state, setState] = React.useState<"loading" | "ready" | "error">("loading");
  const bars = React.useMemo(() => barHeights(url), [url]);

  React.useEffect(() => {
    setPlaying(false);
    setTime(0);
    setDuration(0);
    setState("loading");
  }, [url]);

  React.useEffect(() => {
    if (ref.current) ref.current.playbackRate = speed;
  }, [speed, url]);

  const toggle = () => {
    const a = ref.current;
    if (!a || state === "error") return;
    if (a.paused) void a.play().catch(() => setState("error"));
    else a.pause();
  };

  const seek = (e: React.MouseEvent<HTMLDivElement>) => {
    const a = ref.current;
    if (!a || !duration) return;
    const rect = e.currentTarget.getBoundingClientRect();
    a.currentTime = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width)) * duration;
  };

  const onKeySeek = (e: React.KeyboardEvent) => {
    const a = ref.current;
    if (!a || !duration) return;
    if (e.key === "ArrowRight") a.currentTime = Math.min(duration, a.currentTime + 5);
    else if (e.key === "ArrowLeft") a.currentTime = Math.max(0, a.currentTime - 5);
    else return;
    e.preventDefault();
  };

  const progress = duration ? time / duration : 0;

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2 rounded-lg border bg-card px-3 py-2.5 sm:gap-3">
        <audio
          key={url}
          ref={ref}
          src={url}
          preload="metadata"
          onLoadedMetadata={(e) => {
            setDuration(e.currentTarget.duration);
            setState("ready");
          }}
          onTimeUpdate={(e) => setTime(e.currentTarget.currentTime)}
          onPlay={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
          onEnded={() => setPlaying(false)}
          onError={() => setState("error")}
        />
        <button
          type="button"
          onClick={toggle}
          disabled={state !== "ready"}
          aria-label={playing ? "Pause recording" : "Play recording"}
          className="flex size-10 shrink-0 cursor-pointer items-center justify-center rounded-full bg-primary text-primary-foreground transition-opacity disabled:cursor-not-allowed disabled:opacity-50"
        >
          {state === "loading" ? (
            <Loader2 className="size-4 animate-spin" />
          ) : playing ? (
            <Pause className="size-4 fill-current" />
          ) : (
            <Play className="ml-0.5 size-4 fill-current" />
          )}
        </button>
        <span className="tabular w-11 shrink-0 text-[13px] text-muted-foreground">{clock(time)}</span>
        <div
          role="slider"
          tabIndex={0}
          aria-label="Seek"
          aria-valuemin={0}
          aria-valuemax={Math.round(duration)}
          aria-valuenow={Math.round(time)}
          aria-valuetext={`${clock(time)} of ${clock(duration)}`}
          onClick={seek}
          onKeyDown={onKeySeek}
          className="flex h-9 min-w-0 flex-1 cursor-pointer items-center gap-px overflow-hidden focus-visible:outline-2 focus-visible:outline-ring sm:gap-[2px]"
        >
          {bars.map((h, i) => (
            <span
              key={i}
              className={cn("min-w-px flex-1 rounded-full", i / BARS < progress ? "bg-primary" : "bg-primary/20")}
              style={{ height: `${Math.round(h * 100)}%` }}
            />
          ))}
        </div>
        <span className="tabular hidden w-11 shrink-0 text-right text-[13px] text-muted-foreground sm:inline">{clock(duration)}</span>
        <button
          type="button"
          onClick={() => setSpeed((s) => SPEEDS[(SPEEDS.indexOf(s) + 1) % SPEEDS.length]!)}
          aria-label={`Playback speed ${speed}x. Change speed`}
          className="tabular h-8 shrink-0 cursor-pointer rounded-md border px-2 text-[13px] font-medium hover:bg-muted"
        >
          {Number.isInteger(speed) ? speed.toFixed(1) : String(speed)}x
        </button>
        <a
          href={url}
          target="_blank"
          rel="noopener noreferrer"
          download
          aria-label="Download recording"
          className="flex size-8 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"
        >
          <Download className="size-4" />
        </a>
      </div>
      {state === "error" && (
        <p role="alert" className="rounded-md border border-warning/40 bg-warning-soft px-3 py-2 text-[13px] text-warning">
          This recording can't be played: the storage link returned an error. Older links expire and some are
          access-restricted.{" "}
          <a href={url} target="_blank" rel="noopener noreferrer" className="font-medium underline">
            Try opening it
          </a>
          .
        </p>
      )}
    </div>
  );
}
