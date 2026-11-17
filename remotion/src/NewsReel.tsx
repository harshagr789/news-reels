import React from 'react';
import {
  AbsoluteFill,
  Audio,
  Img,
  Loop,
  OffthreadVideo,
  Sequence,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import {loadFont as loadAnton} from '@remotion/google-fonts/Anton';
import {loadFont as loadInter} from '@remotion/google-fonts/Inter';
import type {Caption, Media, Segment, Timeline} from './types';

const {fontFamily: HEAD} = loadAnton('normal', {weights: ['400'], subsets: ['latin']});
const {fontFamily: BODY} = loadInter('normal', {weights: ['600', '800'], subsets: ['latin']});

// Instagram covers roughly the bottom 20% (caption, buttons) and the right edge; keep text clear of it.
const CAPTION_Y = 1150;
const XFADE = 8; // frames of cross-fade between segments

export const NewsReel: React.FC<Timeline> = (t) => {
  const {fps} = useVideoConfig();
  const f = (s: number) => Math.round(s * fps);
  return (
    <AbsoluteFill style={{backgroundColor: '#0b0d12'}}>
      {t.segments.map((seg, i) => {
        const from = f(seg.start);
        const last = i === t.segments.length - 1;
        const dur = Math.max(1, (last ? t.durationInFrames : f(seg.end)) - from + (last ? 0 : XFADE));
        return (
          <Sequence key={`m${i}`} from={from} durationInFrames={dur} layout="absolute-fill">
            <MediaLayer media={seg.media} seg={seg} first={i === 0} brand={t.brand} />
          </Sequence>
        );
      })}
      <Shade />
      {t.segments.map((seg, i) => {
        const from = f(seg.start);
        const last = i === t.segments.length - 1;
        const dur = Math.max(1, (last ? t.durationInFrames : f(seg.end)) - from);
        return (
          <Sequence key={`h${i}`} from={from} durationInFrames={dur} layout="absolute-fill">
            <Headline seg={seg} brand={t.brand} />
            {seg.media.credit ? <Credit text={seg.media.credit} /> : null}
            {seg.role === 'outro' && t.sourcesLine ? <SourcesLine text={t.sourcesLine} /> : null}
          </Sequence>
        );
      })}
      {t.captions.map((c, i) => {
        const from = f(c.start);
        const dur = Math.max(1, f(c.end) - from);
        return (
          <Sequence key={`c${i}`} from={from} durationInFrames={dur} layout="absolute-fill">
            <CaptionChunk c={c} brand={t.brand} />
          </Sequence>
        );
      })}
      <Sequence from={Math.max(0, t.durationInFrames - f(1.6))} layout="absolute-fill">
        <EndCard brand={t.brand} />
      </Sequence>
      <TopBar t={t} />
      {t.audio ? <Audio src={staticFile(t.audio)} /> : null}
    </AbsoluteFill>
  );
};

const MediaLayer: React.FC<{media: Media; seg: Segment; first: boolean; brand: Timeline['brand']}> = ({
  media, first, brand,
}) => {
  const frame = useCurrentFrame();
  const {durationInFrames, fps} = useVideoConfig();
  const opacity = first ? 1 : interpolate(frame, [0, XFADE], [0, 1], {extrapolateRight: 'clamp'});
  const p = interpolate(frame, [0, Math.max(durationInFrames, 30)], [0, 1], {extrapolateRight: 'clamp'});
  const kb = kenBurns(media.motion, p);

  if (media.kind === 'card' || !media.src) {
    return (
      <AbsoluteFill style={{opacity, background: `radial-gradient(circle at 30% 25%, #2a3350 0%, #0b0d12 70%)`}}>
        <div style={{position: 'absolute', left: -200, top: 600, width: 1500, height: 260, transform: 'rotate(-12deg)',
          background: brand.accent, opacity: 0.12}} />
      </AbsoluteFill>
    );
  }
  const src = staticFile(media.src);
  if (media.kind === 'video') {
    const clipFrames = Math.max(15, Math.round((media.duration || 10) * fps));
    const video = (
      <OffthreadVideo src={src} muted style={{width: '100%', height: '100%', objectFit: 'cover'}} />
    );
    return (
      <AbsoluteFill style={{opacity, transform: `scale(${1 + 0.06 * p})`}}>
        {media.loop ? <Loop durationInFrames={clipFrames}>{video}</Loop> : video}
      </AbsoluteFill>
    );
  }
  if (media.fit === 'blur-fill') {
    return (
      <AbsoluteFill style={{opacity}}>
        <Img src={src} style={{width: '100%', height: '100%', objectFit: 'cover', filter: 'blur(40px) brightness(0.55)',
          transform: 'scale(1.25)'}} />
        <AbsoluteFill style={{justifyContent: 'center', alignItems: 'center'}}>
          <div style={{width: '100%', height: 1180, overflow: 'hidden', marginTop: -60}}>
            <Img src={src} style={{width: '100%', height: '100%', objectFit: 'cover', transform: kb}} />
          </div>
        </AbsoluteFill>
      </AbsoluteFill>
    );
  }
  return (
    <AbsoluteFill style={{opacity}}>
      <Img src={src} style={{width: '100%', height: '100%', objectFit: 'cover', transform: kb}} />
    </AbsoluteFill>
  );
};

function kenBurns(m: Media['motion'], p: number): string {
  switch (m) {
    case 'zoom-out': return `scale(${1.16 - 0.12 * p})`;
    case 'pan-left': return `scale(1.14) translateX(${3 - 6 * p}%)`;
    case 'pan-right': return `scale(1.14) translateX(${-3 + 6 * p}%)`;
    default: return `scale(${1.02 + 0.12 * p})`;
  }
}

const Shade: React.FC = () => (
  <AbsoluteFill style={{background:
    'linear-gradient(180deg, rgba(0,0,0,0.70) 0%, rgba(0,0,0,0.15) 30%, rgba(0,0,0,0.05) 48%, ' +
    'rgba(0,0,0,0.55) 70%, rgba(0,0,0,0.85) 100%)'}} />
);

const TopBar: React.FC<{t: Timeline}> = ({t}) => {
  const frame = useCurrentFrame();
  const w = interpolate(frame, [0, t.durationInFrames], [0, 100], {extrapolateRight: 'clamp'});
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', top: 0, left: 0, height: 10, width: `${w}%`, background: t.brand.accent}} />
      <div style={{position: 'absolute', top: 110, left: 70, display: 'flex', alignItems: 'center', gap: 18}}>
        <div style={{background: t.brand.accent, color: t.brand.accent_text, fontFamily: HEAD, fontSize: 44,
          padding: '6px 20px', borderRadius: 10, letterSpacing: 1}}>{t.brand.name.toUpperCase()}</div>
        {t.kicker ? (
          <div style={{color: 'white', fontFamily: BODY, fontWeight: 800, fontSize: 34, letterSpacing: 3,
            textShadow: '0 2px 8px rgba(0,0,0,0.8)'}}>{t.kicker}</div>
        ) : null}
      </div>
    </AbsoluteFill>
  );
};

const Headline: React.FC<{seg: Segment; brand: Timeline['brand']}> = ({seg, brand}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const hook = seg.role === 'hook';
  const words = seg.onscreen.toUpperCase().split(/\s+/).filter(Boolean);
  const size = hook ? 118 : seg.role === 'outro' ? 92 : 100;
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', top: hook ? 250 : 230, left: 70, right: 110}}>
        {hook ? (
          <div style={{display: 'inline-block', background: '#E8202A', color: 'white', fontFamily: BODY, fontWeight: 800,
            fontSize: 34, letterSpacing: 4, padding: '6px 16px', borderRadius: 8, marginBottom: 22,
            opacity: interpolate(frame, [0, 6], [0, 1], {extrapolateRight: 'clamp'})}}>JUST IN</div>
        ) : null}
        <div style={{fontFamily: HEAD, fontSize: size, lineHeight: 1.12, color: 'white'}}>
          {words.map((w, i) => {
            const s = spring({frame: frame - i * (hook ? 3 : 2), fps, config: {damping: 14, stiffness: 160}});
            const accent = hook ? i === words.length - 1 || i === 0 : i === words.length - 1;
            return (
              <span key={i} style={{display: 'inline-block', marginRight: 22, marginBottom: 10,
                transform: `translateY(${(1 - s) * 60}px) scale(${0.85 + 0.15 * s})`, opacity: s,
                background: accent ? brand.accent : 'transparent', color: accent ? brand.accent_text : 'white',
                padding: accent ? '0 14px' : 0, borderRadius: 8,
                textShadow: accent ? 'none' : '0 4px 18px rgba(0,0,0,0.85)'}}>{w}</span>
            );
          })}
        </div>
      </div>
    </AbsoluteFill>
  );
};

const CaptionChunk: React.FC<{c: Caption; brand: Timeline['brand']}> = ({c, brand}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const now = c.start + frame / fps;
  const pop = spring({frame, fps, config: {damping: 18, stiffness: 220}});
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', top: CAPTION_Y, left: 90, right: 130, textAlign: 'center',
        transform: `scale(${0.9 + 0.1 * pop})`}}>
        {c.words.map((w, i) => {
          const active = now >= w.start && now < w.end + 0.05;
          return (
            <span key={i} style={{display: 'inline-block', margin: '0 16px', fontFamily: BODY, fontWeight: 800,
              fontSize: 76, color: active ? brand.accent : 'white', transform: active ? 'scale(1.04)' : 'none',
              WebkitTextStroke: '3px rgba(0,0,0,0.9)', paintOrder: 'stroke fill',
              textShadow: '0 6px 20px rgba(0,0,0,0.9)'}}>{w.text}</span>
          );
        })}
      </div>
    </AbsoluteFill>
  );
};

const Credit: React.FC<{text: string}> = ({text}) => (
  <AbsoluteFill>
    <div style={{position: 'absolute', top: 190, left: 72, color: 'rgba(255,255,255,0.85)', fontFamily: BODY,
      fontWeight: 600, fontSize: 26, textShadow: '0 2px 6px rgba(0,0,0,0.9)'}}>Credit: {text}</div>
  </AbsoluteFill>
);

const SourcesLine: React.FC<{text: string}> = ({text}) => (
  <AbsoluteFill>
    <div style={{position: 'absolute', top: CAPTION_Y + 170, left: 90, right: 130, textAlign: 'center',
      color: 'rgba(255,255,255,0.8)', fontFamily: BODY, fontWeight: 600, fontSize: 28}}>{text}</div>
  </AbsoluteFill>
);

const EndCard: React.FC<{brand: Timeline['brand']}> = ({brand}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const s = spring({frame, fps, config: {damping: 12}});
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', top: 820, left: 0, right: 0, display: 'flex', justifyContent: 'center'}}>
        <div style={{background: brand.accent, color: brand.accent_text, fontFamily: HEAD, fontSize: 58,
          padding: '14px 36px', borderRadius: 16, transform: `scale(${s})`, boxShadow: '0 10px 40px rgba(0,0,0,0.5)'}}>
          FOLLOW {brand.handle.toUpperCase()} FOR DAILY NEWS
        </div>
      </div>
    </AbsoluteFill>
  );
};
