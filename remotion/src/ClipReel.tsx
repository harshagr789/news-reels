import React from 'react';
import {AbsoluteFill, Audio, OffthreadVideo, Sequence, interpolate, staticFile, useCurrentFrame, useVideoConfig} from 'remotion';
import type {ClipCaption, ClipTimeline, SceneMode} from './clipTypes';
import {SANS, SERIF} from './clipFonts';

// News-outlet clip reel (1080x1920): the real footage with its own sound, a serif headline for the first seconds,
// then sentence subtitles in a dark box. Instagram covers the bottom ~20% and the right edge; text stays clear.
const SIDE = 72;
const SHADOW = '0 2px 18px rgba(0,0,0,0.55)';
const CAPTION_TOP = 1190;
const CAPTION_STACK = 892; // on the seam between the two people of a stack layout
const CAPTION_SLIDE = 1330; // under the speaker's face in a slide layout (slide on top)
const HEADLINE_BOTTOM = 470;
const HEADLINE_TOP = 420;
const TAG_TOP = 250;
const HEAD_SUB_H = 136; // two lines of the in-headline subtitle

// The scene's layout at second `sec` (stack/slide/broll exist only in a picture composed in Python).
const modeAt = (t: ClipTimeline, sec: number): SceneMode => {
  if (t.layout === 'fill') return 'fill';
  const scene = (t.scenes || []).find(([a, b]) => sec >= a && sec < b);
  const mode = scene ? scene[2] : t.layout;
  return t.picture || mode === 'contain' || mode === 'fill' ? mode : 'crop';
};

// The headline sits above the picture when the first scene shows the whole frame.
const headlineContain = (t: ClipTimeline) => modeAt(t, 0) === 'contain';
const headlineInBlock = (t: ClipTimeline) => !headlineContain(t) && t.headline.position === 'bottom';

export function cxAt(track: [number, number][], t: number): number {
  if (!track.length) return 0.5;
  if (t <= track[0][0]) return track[0][1];
  for (let i = 1; i < track.length; i++) {
    if (track[i][0] >= t) {
      const [t0, x0] = track[i - 1];
      const [t1, x1] = track[i];
      return t1 > t0 ? x0 + ((x1 - x0) * (t - t0)) / (t1 - t0) : x1;
    }
  }
  return track[track.length - 1][1];
}

// Where the picture sits in "contain" layout (whole frame, full width, vertically centred).
const containBox = (t: ClipTimeline) => {
  const src = t.source || t.video;
  const h = (src.height * t.width) / src.width;
  const top = Math.round((t.height - h) / 2);
  return {top, bottom: top + h, h};
};

const Footage: React.FC<{t: ClipTimeline}> = ({t}) => {
  const frame = useCurrentFrame();
  const sec = frame / t.fps;
  const src = staticFile(t.video.src);
  if (t.picture) {
    // already laid out at the reel's size (crops cut from the source's own pixels)
    return (
      <AbsoluteFill style={{backgroundColor: '#000'}}>
        <OffthreadVideo src={src} muted style={{position: 'absolute', left: 0, top: 0, width: t.width, height: t.height}} />
      </AbsoluteFill>
    );
  }
  const cover = Math.max(t.width / t.video.width, t.height / t.video.height);
  const w = t.video.width * cover;
  const h = t.video.height * cover;
  const mode = modeAt(t, sec);
  if (mode === 'contain') {
    const box = containBox(t);
    return (
      <AbsoluteFill style={{backgroundColor: '#000'}}>
        <OffthreadVideo src={src} muted style={{position: 'absolute', left: (t.width - w) / 2, top: (t.height - h) / 2,
          width: w, height: h, filter: 'blur(40px) brightness(0.42)', transform: 'scale(1.12)'}} />
        <OffthreadVideo src={src} muted style={{position: 'absolute', left: 0, top: box.top, width: t.width, height: box.h}} />
      </AbsoluteFill>
    );
  }
  const cx = mode === 'crop' ? cxAt(t.track, sec) : 0.5;
  const left = Math.min(0, Math.max(t.width - w, t.width / 2 - cx * w));
  return (
    <AbsoluteFill style={{backgroundColor: '#000'}}>
      <OffthreadVideo src={src} muted style={{position: 'absolute', left, top: (t.height - h) / 2, width: w, height: h}} />
    </AbsoluteFill>
  );
};

const Headline: React.FC<{t: ClipTimeline}> = ({t}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const endF = Math.round(t.headline.end * fps);
  // Fully visible on frame 0 (the cover), fades out at the end.
  const k = interpolate(frame, [endF - 8, endF], [1, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const n = t.headline.text.length;
  const size = n > 95 ? 68 : n > 72 ? 74 : 82;
  const contain = headlineContain(t);
  const bottom = headlineInBlock(t);
  const pos: React.CSSProperties = contain
    ? {bottom: t.height - containBox(t).top + 44}
    : bottom ? {bottom: HEADLINE_BOTTOM} : {top: HEADLINE_TOP};
  const shade = bottom
    ? 'linear-gradient(180deg, rgba(0,0,0,0) 38%, rgba(0,0,0,0.6) 72%, rgba(0,0,0,0.45) 100%)'
    : 'linear-gradient(180deg, rgba(0,0,0,0.62) 6%, rgba(0,0,0,0.4) 34%, rgba(0,0,0,0) 56%)';
  const tagTop = contain ? containBox(t).bottom + 28 : TAG_TOP;
  // a bottom headline sits where the subtitles go: subtitles spoken under it (a translated opening line) are
  // shown in the headline block, in a box of fixed height so the headline doesn't jump
  const sec = frame / fps;
  const head = bottom ? t.captions.filter((c) => c.start < t.headline.end) : [];
  const cur = head.find((c) => sec >= c.start && sec < Math.min(c.end, t.headline.end));
  return (
    <AbsoluteFill style={{opacity: k}}>
      {contain ? null : <AbsoluteFill style={{background: shade}} />}
      <div style={{position: 'absolute', left: SIDE, right: SIDE + 40, ...pos}}>
        {t.headline.kicker ? (
          <div style={{fontFamily: SANS, fontWeight: 700, fontSize: 26, letterSpacing: 3, color: 'white',
            textTransform: 'uppercase', marginBottom: 16, textShadow: SHADOW}}>{t.headline.kicker}</div>
        ) : null}
        <div style={{fontFamily: SERIF, fontWeight: 500, fontSize: size, lineHeight: 1.08, letterSpacing: -0.6,
          color: 'white', textShadow: SHADOW, textWrap: 'pretty'} as React.CSSProperties}>{t.headline.text}</div>
        {head.length ? (
          <div style={{height: HEAD_SUB_H, marginTop: 26}}>
            {cur ? (
              <span style={{fontFamily: SANS, fontWeight: 500, fontSize: 44, lineHeight: 1.5, color: 'white',
                background: 'rgba(0,0,0,0.62)', padding: '5px 14px', boxDecorationBreak: 'clone',
                WebkitBoxDecorationBreak: 'clone'} as React.CSSProperties}>{cur.text}</span>
            ) : null}
          </div>
        ) : null}
      </div>
      {t.tag.length ? (
        <div style={{position: 'absolute', top: tagTop, right: SIDE, textAlign: 'right', fontFamily: SERIF,
          fontWeight: 400, fontSize: 32, lineHeight: 1.22, color: 'white', textShadow: SHADOW}}>
          {t.tag.map((x, i) => <div key={i}>{x}</div>)}
        </div>
      ) : null}
    </AbsoluteFill>
  );
};

const Credit: React.FC<{t: ClipTimeline}> = ({t}) => {
  const frame = useCurrentFrame();
  const k = interpolate(frame, [0, 8], [0, 0.8], {extrapolateRight: 'clamp'});
  const top = t.layout === 'contain' ? containBox(t).bottom + 20 : TAG_TOP;
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', top, right: SIDE, opacity: k, fontFamily: SANS, fontWeight: 500,
        fontSize: 24, color: 'white', textShadow: SHADOW}}>{t.credit}</div>
    </AbsoluteFill>
  );
};

// A dark band over a source pop-up or banner at the picture's edge (fades in and out over 4 frames).
const Mask: React.FC<{t: ClipTimeline; edge: 'top' | 'bottom'; share: number; at: number}> = ({t, edge, share, at}) => {
  const frame = useCurrentFrame();
  const {durationInFrames} = useVideoConfig();
  const k = interpolate(frame, [0, 4, durationInFrames - 4, durationInFrames], [0, 1, 1, 0],
    {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const contain = modeAt(t, at) === 'contain';
  const box = contain ? containBox(t) : {top: 0, bottom: t.height, h: t.height};
  const h = Math.round(box.h * share);
  const top = edge === 'top' ? box.top : box.bottom - h;
  // a heavy blur, darkened, so the pop-up's text and edges vanish but the picture's colours stay; it fades in
  // at the inner edge
  const fade = edge === 'top' ? 'linear-gradient(0deg, transparent 0%, #000 14%)'
    : 'linear-gradient(180deg, transparent 0%, #000 14%)';
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', left: 0, right: 0, top, height: h, opacity: k,
        background: 'rgba(0,0,0,0.72)',
        backdropFilter: 'blur(40px) brightness(0.5)', WebkitBackdropFilter: 'blur(40px) brightness(0.5)',
        maskImage: fade, WebkitMaskImage: fade} as React.CSSProperties} />
    </AbsoluteFill>
  );
};

const Subtitle: React.FC<{c: ClipCaption; top: number}> = ({c, top}) => {
  const frame = useCurrentFrame();
  const k = interpolate(frame, [0, 3], [0, 1], {extrapolateRight: 'clamp'});
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', top, left: 90, right: 90, textAlign: 'center', opacity: k,
        textWrap: 'balance'} as React.CSSProperties}>
        <span style={{fontFamily: SANS, fontWeight: 500, fontSize: 46, lineHeight: 1.52, color: 'white',
          background: 'rgba(0,0,0,0.62)', padding: '5px 14px', boxDecorationBreak: 'clone',
          WebkitBoxDecorationBreak: 'clone'} as React.CSSProperties}>{c.text}</span>
      </div>
    </AbsoluteFill>
  );
};

export const ClipReel: React.FC<ClipTimeline> = (t) => {
  const {fps} = useVideoConfig();
  const f = (s: number) => Math.round(s * fps);
  const headEnd = Math.min(t.durationInFrames, f(t.headline.end));
  // subtitles sit under the picture in whole-frame scenes, on the seam of a stack, under the speaker's face in a
  // slide layout, in the lower third otherwise
  const capTop = (at: number) => {
    const mode = modeAt(t, at);
    if (mode === 'contain') return containBox(t).bottom + 80;
    if (mode === 'stack') return CAPTION_STACK;
    if (mode === 'slide') return CAPTION_SLIDE;
    return CAPTION_TOP;
  };
  return (
    <AbsoluteFill style={{backgroundColor: '#000'}}>
      <Audio src={staticFile(t.video.src)} />
      <Footage t={t} />
      {(t.masks || []).map((k, i) => {
        const from = f(k.from);
        const dur = Math.min(t.durationInFrames, f(k.to)) - from;
        return dur > 0 ? (
          <Sequence key={`m${i}`} from={from} durationInFrames={dur} layout="absolute-fill">
            <Mask t={t} edge={k.edge} share={k.share} at={k.from} />
          </Sequence>
        ) : null;
      })}
      <Sequence from={0} durationInFrames={Math.max(1, headEnd)} layout="absolute-fill">
        <Headline t={t} />
      </Sequence>
      {t.credit && headEnd < t.durationInFrames ? (
        <Sequence from={headEnd} durationInFrames={t.durationInFrames - headEnd} layout="absolute-fill">
          <Credit t={t} />
        </Sequence>
      ) : null}
      {t.captions.map((c, i) => {
        // under a bottom headline the subtitle is in the headline block until the headline goes
        const start = headlineInBlock(t) ? Math.max(c.start, t.headline.end) : c.start;
        const from = f(start);
        const dur = Math.min(t.durationInFrames, f(c.end)) - from;
        return dur > 0 ? (
          <Sequence key={i} from={from} durationInFrames={dur} layout="absolute-fill">
            <Subtitle c={c} top={capTop((start + c.end) / 2)} />
          </Sequence>
        ) : null;
      })}
    </AbsoluteFill>
  );
};
