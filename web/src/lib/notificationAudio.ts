/*
 * Subtle WebAudio chime synthesizer for background completion & approval alerts.
 * Zero external audio assets; unlocks lazily on first user gesture and throttles bursts.
 */
import type { BackgroundNotificationKind } from "./backgroundNotifications";

const CHIME_COOLDOWN_MS = 1500;

let sharedAudioCtx: AudioContext | null = null;
let unlockRegistered = false;
let lastChimeAtMs = 0;

function getAudioContextConstructor(): (new () => AudioContext) | null {
  if (typeof window === "undefined") return null;
  const win = window as unknown as {
    AudioContext?: new () => AudioContext;
    webkitAudioContext?: new () => AudioContext;
  };
  return win.AudioContext ?? win.webkitAudioContext ?? null;
}

function ensureAudioContext(): AudioContext | null {
  if (sharedAudioCtx) return sharedAudioCtx;
  const Ctor = getAudioContextConstructor();
  if (!Ctor) return null;
  try {
    sharedAudioCtx = new Ctor();
    return sharedAudioCtx;
  } catch {
    return null;
  }
}

export function unlockNotificationAudio(): () => void {
  if (typeof window === "undefined" || unlockRegistered) {
    return () => {};
  }
  unlockRegistered = true;

  const unlock = () => {
    const ctx = ensureAudioContext();
    if (ctx && ctx.state === "suspended") {
      void ctx.resume().catch(() => {});
    }
    window.removeEventListener("pointerdown", unlock, true);
    window.removeEventListener("keydown", unlock, true);
  };

  window.addEventListener("pointerdown", unlock, { capture: true, passive: true });
  window.addEventListener("keydown", unlock, { capture: true, passive: true });

  return () => {
    unlockRegistered = false;
    window.removeEventListener("pointerdown", unlock, true);
    window.removeEventListener("keydown", unlock, true);
  };
}

const CHIME_PATTERNS: Readonly<
  Record<BackgroundNotificationKind, readonly { freq: number; delay: number; duration: number }[]>
> = {
  // Calm ascending fifth (C5 -> G5)
  completion: [
    { freq: 523.25, delay: 0, duration: 0.14 },
    { freq: 783.99, delay: 0.09, duration: 0.22 },
  ],
  // Gentle attention pair (E5 -> F#5)
  approval: [
    { freq: 659.25, delay: 0, duration: 0.14 },
    { freq: 739.99, delay: 0.12, duration: 0.2 },
  ],
  // Soft descending interval (G4 -> D4)
  failed: [
    { freq: 392.0, delay: 0, duration: 0.14 },
    { freq: 293.66, delay: 0.11, duration: 0.22 },
  ],
};

export async function playGentleNotificationChime(
  kind: BackgroundNotificationKind,
  options: { readonly bypassCooldown?: boolean } = {},
): Promise<boolean> {
  const now = Date.now();
  if (!options.bypassCooldown && now - lastChimeAtMs < CHIME_COOLDOWN_MS) {
    return false;
  }
  const ctx = ensureAudioContext();
  if (!ctx) return false;
  try {
    if (ctx.state === "suspended") {
      await ctx.resume();
    }
    if (ctx.state !== "running") return false;

    lastChimeAtMs = now;
    const startAt = ctx.currentTime + 0.01;
    const notes = CHIME_PATTERNS[kind];

    for (const note of notes) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(note.freq, startAt + note.delay);

      gain.gain.setValueAtTime(0.0001, startAt + note.delay);
      gain.gain.linearRampToValueAtTime(0.055, startAt + note.delay + 0.018);
      gain.gain.exponentialRampToValueAtTime(0.0001, startAt + note.delay + note.duration);

      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(startAt + note.delay);
      osc.stop(startAt + note.delay + note.duration + 0.02);
    }
    return true;
  } catch {
    return false;
  }
}
