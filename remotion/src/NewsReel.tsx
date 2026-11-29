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
import {Video} from '@remotion/media';
import {colorCorrection} from '@remotion/effects/color-correction';
import {regionBlur} from '@remotion/effects/region-blur';
import {TransitionSeries, linearTiming, type TransitionPresentation} from '@remotion/transitions';
import {fade} from '@remotion/transitions/fade';
import {slide} from '@remotion/transitions/slide';
import {wipe} from '@remotion/transitions/wipe';
import type {Box, Brand, Caption, Label, Segment, Shot, Stat, Timeline} from './types';
import {BODY, HEAD} from './fonts';
import {CleanCaption, SOURCES_TOP_CLEAN} from './CleanCaption';
import {PlainCaption, PlainEndCard, PlainHeadline, PlainSources, PlainStat, PlainTopBar} from './Plain';
import {VisualLayer} from './Visuals';
import {MapShot} from './MapShot';
import {NameLowerThird} from './name-lower-third.element';
import {LocationLowerThird} from './location-lower-third.element';

export {BODY, HEAD};

// Layout (1080x1920). Instagram covers roughly the bottom 20% and the right edge; text stays clear of it.
const HEADLINE_TOP = 230;
const STAT_TOP = 800;
const CAPTION_Y = 1140;
// lower-third band (newsreels/captions.py LABEL_ZONE keeps subtitles out of it)
const LABEL_TOP = 1190;
// frames each transition into a shot takes; the incoming shot still starts on its word (the outgoing one runs on)
const TRANSITION_FRAMES: Record<string, number> = {fade: 6, slide: 10, wipe: 10};

const presentation = (kind: string) => (kind === 'slide' ? slide({direction: 'from-right'})
  : kind === 'wipe' ? wipe({direction: 'from-left'}) : fade()) as TransitionPresentation<Record<string, unknown>>;

const ShotTrack: React.FC<{t: Timeline}> = ({t}) => {
  const {fps} = useVideoConfig();
  const f = (s: number) => Math.round(s * fps);
  const startOf = (i: number) => (i < t.shots.length ? f(t.shots[i].start) : t.durationInFrames);
  const items: React.ReactNode[] = [];
  t.shots.forEach((sh, i) => {
    const span = startOf(i + 1) - startOf(i);
    if (span < 1) return;
    const next = t.shots[i + 1];
    const nextSpan = next ? startOf(i + 2) - startOf(i + 1) : 0;
    const tf = next && TRANSITION_FRAMES[next.transition] && nextSpan >= 1
      ? Math.max(0, Math.min(TRANSITION_FRAMES[next.transition], nextSpan, span)) : 0;
    items.push(
      <TransitionSeries.Sequence key={`s${i}`} durationInFrames={span + tf}>
        <ShotLayer shot={sh} brand={t.brand} punchAmt={t.punch ?? 1.015} />
      </TransitionSeries.Sequence>,
    );
    if (tf > 0 && next) {
      items.push(<TransitionSeries.Transition key={`t${i}`} presentation={presentation(next.transition)}
        timing={linearTiming({durationInFrames: tf})} />);
    }
  });
  return <TransitionSeries>{items}</TransitionSeries>;
};

export const NewsReel: React.FC<Timeline> = (t) => {
  const {fps} = useVideoConfig();
  const f = (s: number) => Math.round(s * fps);
  const endFrame = f(t.narrationEnd);
  const plain = t.style !== 'bold';
  const clean = t.captionStyle === 'clean';
  return (
    <AbsoluteFill style={{backgroundColor: '#0b0d12'}}>
      <ShotTrack t={t} />
      <Shade />
      {(t.visuals || []).map((v, i) => {
        const from = f(v.start);
        return (
          <Sequence key={`v${i}`} from={from} durationInFrames={Math.max(1, Math.min(endFrame, f(v.end)) - from)}
            layout="absolute-fill">
            <VisualLayer v={v} brand={t.brand} />
          </Sequence>
        );
      })}
      {t.segments.map((seg, i) => {
        const from = f(seg.start);
        const dur = Math.max(1, Math.min(endFrame, f(seg.end)) - from);
        const badge = i === 0 ? t.badge : '';
        return (
          <Sequence key={`h${i}`} from={from} durationInFrames={dur} layout="absolute-fill">
            {plain
              ? <PlainHeadline seg={seg} brand={t.brand} badge={badge} text={seg.onscreenPlain || seg.onscreen} />
              : <Headline seg={seg} brand={t.brand} badge={badge} />}
            {seg.role === 'outro' && t.sourcesLine
              ? (plain ? <PlainSources text={t.sourcesLine} clean={clean} />
                : <SourcesLine text={t.sourcesLine} clean={clean} />) : null}
          </Sequence>
        );
      })}
      {t.segments.filter((s) => s.stat).map((seg, i) => {
        const st = seg.stat as Stat;
        const from = f(st.at);
        return (
          <Sequence key={`st${i}`} from={from} durationInFrames={Math.max(1, Math.min(endFrame, f(seg.end)) - from)}
            layout="absolute-fill">
            {plain ? <PlainStat stat={st} /> : <StatCard stat={st} brand={t.brand} />}
          </Sequence>
        );
      })}
      {t.showCredits ? t.shots.map((sh, i) => (sh.credit ? (
        <Sequence key={`c${i}`} from={f(sh.start)} durationInFrames={Math.max(1, Math.min(endFrame, f(sh.end)) - f(sh.start))}
          layout="absolute-fill">
          <Credit text={sh.credit} />
        </Sequence>
      ) : null)) : null}
      {t.shots.filter((sh) => sh.label).map((sh, i) => {
        const lb = sh.label as Label;
        const from = f(lb.at);
        return (
          <Sequence key={`lb${i}`} from={from} durationInFrames={Math.max(1, Math.min(endFrame, f(lb.until)) - from)}
            layout="absolute-fill">
            <LowerThird label={lb} brand={t.brand} />
          </Sequence>
        );
      })}
      {t.captions.map((c, i) => {
        const from = f(c.start);
        return (
          <Sequence key={`k${i}`} from={from} durationInFrames={Math.max(1, f(c.end) - from)} layout="absolute-fill">
            {clean ? <CleanCaption c={c} /> : plain ? <PlainCaption c={c} /> : <CaptionChunk c={c} brand={t.brand} />}
          </Sequence>
        );
      })}
      <Sequence from={endFrame} layout="absolute-fill">
        {plain ? <PlainEndCard brand={t.brand} /> : <EndCard brand={t.brand} />}
      </Sequence>
      {plain ? <PlainTopBar t={t} /> : <TopBar t={t} />}
      {t.audio ? <Audio src={staticFile(t.audio)} /> : null}
      {t.music ? <MusicBed t={t} /> : null}
      {t.sfx.map((x, i) => (
        <Sequence key={`fx${i}`} from={f(x.at)} durationInFrames={f(1.2)}>
          <Audio src={staticFile(x.src)} volume={x.volume} />
        </Sequence>
      ))}
    </AbsoluteFill>
  );
};

// ------------------------------------------------------------------ lower thirds (remotion Elements)
const LowerThird: React.FC<{label: Label; brand: Brand}> = ({label, brand}) => (
  <AbsoluteFill>
    <div style={{position: 'absolute', left: 72, top: LABEL_TOP}}>
      {label.kind === 'place'
        ? <LocationLowerThird location={label.title} detail={label.sub || ''} accent={brand.accent} />
        : <NameLowerThird fullName={label.title} role={label.sub || ''} accent={brand.accent}
          accentText={brand.accent_text} />}
    </div>
  </AbsoluteFill>
);

// ------------------------------------------------------------------ visuals
const ShotLayer: React.FC<{shot: Shot; brand: Brand; punchAmt: number}> = ({shot, brand, punchAmt}) => {
  const frame = useCurrentFrame();
  const {durationInFrames, fps} = useVideoConfig();
  const p = interpolate(frame, [0, Math.max(durationInFrames, 20)], [0, 1], {extrapolateRight: 'clamp'});
  const opacity = 1;  // fades, slides and wipes come from the TransitionSeries around the shot
  // hard cuts can land with a slight punch so the edit feels intentional (render.cut_punch; 1 = none)
  const punch = shot.transition === 'cut' && punchAmt > 1
    ? interpolate(frame, [0, 6], [punchAmt, 1], {extrapolateRight: 'clamp'}) : 1;
  const [z0, z1] = shot.zoom || [1, 1.08];
  const zoom = (z0 + (z1 - z0) * p) * punch;
  const [ox, oy] = shot.origin || [0.5, 0.5];
  const origin = `${ox * 100}% ${oy * 100}%`;

  if (shot.kind === 'map' && shot.map) {
    return <MapShot shot={shot} brand={brand} opacity={opacity} />;
  }
  if (shot.kind === 'card' || !shot.src) {
    return (
      <AbsoluteFill style={{opacity, background: 'radial-gradient(circle at 30% 25%, #2a3350 0%, #0b0d12 70%)'}}>
        <div style={{position: 'absolute', left: -200, top: 640, width: 1500, height: 260, transform: 'rotate(-12deg)',
          background: brand.accent, opacity: 0.14}} />
      </AbsoluteFill>
    );
  }
  if (shot.px) {
    return <FramedShot shot={shot} zoom={zoom} p={p} opacity={opacity} />;
  }
  const src = staticFile(shot.src);
  if (shot.kind === 'video') {
    const startFrom = Math.round((shot.trim || 0) * fps);
    const len = Math.max(15, Math.round(((shot.clipLen || 10) - (shot.trim || 0)) * fps));
    const loop = (el: React.ReactElement) => (shot.loop ? <Loop durationInFrames={len}>{el}</Loop> : el);
    if (shot.fit === 'contain') {
      // screen recordings, charts and low-resolution sources: the whole frame over a blurred copy
      return (
        <AbsoluteFill style={{opacity}}>
          {loop(<OffthreadVideo src={src} muted startFrom={startFrom} style={{width: '100%', height: '100%',
            objectFit: 'cover', filter: 'blur(40px) brightness(0.5)', transform: 'scale(1.25)'}} />)}
          <AbsoluteFill style={{display: 'flex', justifyContent: 'center', alignItems: 'center',
            transform: `scale(${zoom})`}}>
            {loop(<OffthreadVideo src={src} muted startFrom={startFrom}
              style={{width: '100%', height: 'auto', maxHeight: '100%', objectFit: 'contain'}} />)}
          </AbsoluteFill>
        </AbsoluteFill>
      );
    }
    const [vx, vy] = shot.pos || [0.5, 0.5];
    const video = <OffthreadVideo src={src} muted startFrom={startFrom}
      style={{width: '100%', height: '100%', objectFit: 'cover', objectPosition: `${vx * 100}% ${vy * 100}%`}} />;
    return (
      <AbsoluteFill style={{opacity, transform: `scale(${zoom})`, transformOrigin: origin}}>
        {loop(video)}
      </AbsoluteFill>
    );
  }
  if (shot.fit === 'contain') {
    // charts/screenshots shown whole; "compact" keeps them between the headline and a stat card
    const box = shot.compact
      ? {position: 'absolute' as const, top: 500, left: 90, width: 900, height: 290}
      : {position: 'absolute' as const, top: 500, left: 40, width: 1000, height: 600};
    return (
      <AbsoluteFill style={{opacity}}>
        <Img src={src} style={{width: '100%', height: '100%', objectFit: 'cover', filter: 'blur(40px) brightness(0.5)',
          transform: 'scale(1.25)'}} />
        <div style={{...box, display: 'flex', justifyContent: 'center', alignItems: 'center'}}>
          <Img src={src} style={{maxWidth: '100%', maxHeight: '100%', objectFit: 'contain', borderRadius: 18,
            boxShadow: '0 20px 60px rgba(0,0,0,0.6)', transform: `scale(${zoom})`}} />
        </div>
      </AbsoluteFill>
    );
  }
  const [px, py] = shot.pos || [0.5, 0.5];
  const x = shot.panX ? interpolate(p, [0, 1], shot.panX) : px;
  return (
    <AbsoluteFill style={{opacity}}>
      <Img src={src} style={{width: '100%', height: '100%', objectFit: 'cover',
        objectPosition: `${x * 100}% ${py * 100}%`, transform: `scale(${zoom})`, transformOrigin: origin}} />
    </AbsoluteFill>
  );
};

// ------------------------------------------------------------------ exact framing (newsreels/reframe.py)
type Rect = {x: number; y: number; w: number; h: number};
const FULL: Rect = {x: 0, y: 0, w: 1080, h: 1920};

const clampAxis = (c: number, lo: number, hi: number, half: number) =>
  (hi - lo <= 2 * half ? (lo + hi) / 2 : Math.min(hi - half, Math.max(lo + half, c)));

// where the whole source sits inside a cover view: the box fills the view times `zoom`, centred on `cam` but
// never showing anything outside the box (mirrors view_rect() in newsreels/reframe.py)
const coverPlace = (px: [number, number], box: Box, v: Rect, cam: [number, number], zoom: number) => {
  const [w, h] = px;
  const s = Math.max(v.w / ((box[2] - box[0]) * w), v.h / ((box[3] - box[1]) * h)) * zoom;
  const hw = v.w / 2 / s / w;
  const hh = v.h / 2 / s / h;
  const cx = clampAxis(cam[0], box[0], box[2], hw);
  const cy = clampAxis(cam[1], box[1], box[3], hh);
  return {left: v.w / 2 - cx * w * s, top: v.h / 2 - cy * h * s, width: w * s, height: h * s};
};

const trackAt = (track: [number, number, number][], t: number): [number, number] => {
  if (!track.length) return [0.5, 0.5];
  if (t <= track[0][0]) return [track[0][1], track[0][2]];
  for (let i = 1; i < track.length; i++) {
    const a = track[i - 1];
    const b = track[i];
    if (t <= b[0]) {
      const k = (t - a[0]) / Math.max(1e-6, b[0] - a[0]);
      return [a[1] + (b[1] - a[1]) * k, a[2] + (b[2] - a[2]) * k];
    }
  }
  const z = track[track.length - 1];
  return [z[1], z[2]];
};

export const FramedShot: React.FC<{shot: Shot; zoom: number; p: number; opacity: number}> = ({shot, zoom, p, opacity}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const px = shot.px as [number, number];
  const box: Box = shot.box || [0, 0, 1, 1];
  const src = staticFile(shot.src as string);
  const video = shot.kind === 'video';
  const trim = shot.trim || 0;
  const len = Math.max(15, Math.round(((shot.clipLen || 10) - trim) * fps));
  const startFrom = Math.round(trim * fps);
  // the clip's own time now (the track is keyed in source seconds)
  const srcTime = trim + (shot.loop ? frame % len : frame) / fps;
  // @remotion/effects on the picture: blur the source's own burned-in text, lift a dark item. The effects work in
  // the element's UV space, which is the whole source frame here (objectFit fill), so mask boxes apply as they are.
  const needsFx = !!shot.grade || !!(shot.masks && shot.masks.length);
  const effects = needsFx ? [
    ...(shot.grade ? [colorCorrection({exposure: shot.grade.exposure, shadows: shot.grade.shadows})] : []),
    ...(shot.masks || []).filter((m) => !video || (m.from <= srcTime && srcTime < m.to)).map((m) => regionBlur({
      topLeft: [m.box[0], m.box[1]], bottomRight: [m.box[2], m.box[3]], blurRadius: 70, feather: 14, roundness: 0.25})),
  ] : undefined;
  const media = (style: React.CSSProperties, key: string) => {
    const st: React.CSSProperties = {position: 'absolute', objectFit: 'fill', maxWidth: 'none', ...style};
    if (!video) return <Img key={key} src={src} style={st} effects={effects} />;
    const el = needsFx
      ? <Video key={key} src={src} muted trimBefore={startFrom} objectFit="fill" style={st} effects={effects} />
      : <OffthreadVideo key={key} src={src} muted startFrom={startFrom} style={st} />;
    return shot.loop ? <Loop key={`l${key}`} durationInFrames={len} layout="none">{el}</Loop> : el;
  };
  const view = (v: Rect, cam: [number, number], z: number, key: string) => {
    const pl = coverPlace(px, box, v, cam, z);
    return (
      <div key={key} style={{position: 'absolute', left: v.x, top: v.y, width: v.w, height: v.h, overflow: 'hidden'}}>
        {media(pl, key)}
      </div>
    );
  };
  if (shot.fit === 'stack' && shot.panels && shot.panels.length >= 2) {
    const half = 960;
    return (
      <AbsoluteFill style={{opacity, backgroundColor: '#0b0d12'}}>
        {view({x: 0, y: 0, w: 1080, h: half}, shot.panels[0].cam, shot.panels[0].zoom * zoom, 'top')}
        {view({x: 0, y: half, w: 1080, h: half}, shot.panels[1].cam, shot.panels[1].zoom * zoom, 'bottom')}
        <div style={{position: 'absolute', left: 0, right: 0, top: half - 3, height: 6, background: '#0b0d12'}} />
      </AbsoluteFill>
    );
  }
  if (shot.fit === 'contain') {
    const [vx, vy, vw, vh] = shot.view || [0, 470, 1080, 640];
    const [w, h] = px;
    const bw = (box[2] - box[0]) * w;
    const bh = (box[3] - box[1]) * h;
    const s = Math.min(vw / bw, vh / bh) * zoom;
    const W2 = bw * s;
    const H2 = bh * s;
    const back = shot.bg
      ? <AbsoluteFill style={{backgroundColor: shot.bg}} />
      : (
        <AbsoluteFill style={{filter: 'blur(40px) brightness(0.5)', transform: 'scale(1.25)'}}>
          {view(FULL, [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2], 1, 'bg')}
        </AbsoluteFill>
      );
    return (
      <AbsoluteFill style={{opacity}}>
        {back}
        <div style={{position: 'absolute', left: vx + (vw - W2) / 2, top: vy + (vh - H2) / 2, width: W2, height: H2,
          overflow: 'hidden', borderRadius: video || shot.bg ? 0 : 14,
          boxShadow: shot.bg ? 'none' : '0 20px 60px rgba(0,0,0,0.6)'}}>
          {media({left: -box[0] * w * s, top: -box[1] * h * s, width: w * s, height: h * s}, 'fg')}
        </div>
      </AbsoluteFill>
    );
  }
  let cam: [number, number] = [0.5, 0.5];
  if (video && shot.track && shot.track.length) {
    cam = trackAt(shot.track, srcTime);
  } else if (shot.cam) {
    const [a, b] = shot.cam;
    cam = [a[0] + (b[0] - a[0]) * p, a[1] + (b[1] - a[1]) * p];
  }
  return (
    <AbsoluteFill style={{opacity}}>
      {view(FULL, cam, zoom, 'main')}
    </AbsoluteFill>
  );
};

const Shade: React.FC = () => (
  <AbsoluteFill style={{background:
    'linear-gradient(180deg, rgba(0,0,0,0.72) 0%, rgba(0,0,0,0.25) 26%, rgba(0,0,0,0) 40%, ' +
    'rgba(0,0,0,0.05) 52%, rgba(0,0,0,0.6) 70%, rgba(0,0,0,0.82) 100%)'}} />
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
          <div style={{color: 'white', fontFamily: BODY, fontWeight: 800, fontSize: 34, letterSpacing: 4,
            textShadow: '0 2px 8px rgba(0,0,0,0.8)'}}>{t.kicker}</div>
        ) : null}
      </div>
    </AbsoluteFill>
  );
};

export const HeadlineWords: React.FC<{text: string; size: number; brand: Brand; frame: number; fps: number;
  hook: boolean; accentAll?: boolean}> = ({text, size, brand, frame, fps, hook, accentAll}) => {
  const words = text.toUpperCase().split(/\s+/).filter(Boolean);
  return (
    <div style={{fontFamily: HEAD, fontSize: size, lineHeight: 1.12, color: 'white', textWrap: 'balance'} as React.CSSProperties}>
      {words.map((w, i) => {
        // the hook is fully visible on frame 0 (thumbnail, fast scrollers) and only settles; others spring in
        const s = hook ? 1 : spring({frame: frame - i, fps, config: {damping: 16, stiffness: 240}});
        const settle = hook ? interpolate(frame, [0, 8], [1.06, 1], {extrapolateRight: 'clamp'}) : 1;
        const accent = accentAll || (hook ? i === 0 || i === words.length - 1 : i === words.length - 1);
        return (
          <span key={i} style={{display: 'inline-block', marginRight: 22, marginBottom: 10,
            transform: `translateY(${(1 - s) * 60}px) scale(${(0.85 + 0.15 * s) * settle})`, opacity: s,
            background: accent ? brand.accent : 'transparent', color: accent ? brand.accent_text : 'white',
            padding: accent ? '0 14px' : 0, borderRadius: 8,
            textShadow: accent ? 'none' : '0 4px 18px rgba(0,0,0,0.85)'}}>{w}</span>
        );
      })}
    </div>
  );
};

const Headline: React.FC<{seg: Segment; brand: Brand; badge: string}> = ({seg, brand, badge}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const hook = seg.role === 'hook';
  const size = hook ? 118 : seg.role === 'outro' ? 92 : 100;
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', top: HEADLINE_TOP, left: 70, right: 110}}>
        {hook && badge ? (
          <div style={{display: 'inline-block', background: '#E8202A', color: 'white', fontFamily: BODY, fontWeight: 800,
            fontSize: 34, letterSpacing: 4, padding: '6px 16px', borderRadius: 8, marginBottom: 18}}>{badge}</div>
        ) : null}
        <HeadlineWords text={seg.onscreen} size={size} brand={brand} frame={frame} fps={fps} hook={hook} />
      </div>
    </AbsoluteFill>
  );
};

const StatCard: React.FC<{stat: Stat; brand: Brand}> = ({stat, brand}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const pop = spring({frame, fps, config: {damping: 12, stiffness: 170}});
  // shown as it is from its first frame: a count-up passes through numbers that are not in the story
  const shown = stat.value;
  const arrow = stat.direction === 'up' ? '\u25B2' : stat.direction === 'down' ? '\u25BC' : '';
  const arrowColor = stat.direction === 'up' ? '#22E07A' : '#FF4D4D';
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', top: stat.top ?? STAT_TOP, left: 0, right: 0, display: 'flex', justifyContent: 'center',
        transform: `scale(${0.6 + 0.4 * pop})`, opacity: Math.min(1, pop * 1.4)}}>
        <div style={{background: 'rgba(10,12,18,0.82)', border: `5px solid ${brand.accent}`, borderRadius: 28,
          padding: '18px 44px 22px', textAlign: 'center', boxShadow: '0 16px 50px rgba(0,0,0,0.55)', minWidth: 520}}>
          <div style={{fontFamily: HEAD, fontSize: 150, lineHeight: 1.05, color: 'white', display: 'flex',
            alignItems: 'center', justifyContent: 'center', gap: 18}}>
            {arrow ? <span style={{color: arrowColor, fontSize: 92}}>{arrow}</span> : null}
            <span>{shown}</span>
          </div>
          {stat.label ? (
            <div style={{fontFamily: BODY, fontWeight: 800, fontSize: 38, color: brand.accent, letterSpacing: 2,
              textTransform: 'uppercase', marginTop: 4}}>{stat.label}</div>
          ) : null}
        </div>
      </div>
    </AbsoluteFill>
  );
};

const CaptionChunk: React.FC<{c: Caption; brand: Brand}> = ({c, brand}) => {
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
    <div style={{position: 'absolute', top: 186, left: 72, color: 'rgba(255,255,255,0.9)', fontFamily: BODY,
      fontWeight: 600, fontSize: 30, textShadow: '0 2px 6px rgba(0,0,0,0.95)'}}>Credit: {text}</div>
  </AbsoluteFill>
);

const SourcesLine: React.FC<{text: string; clean?: boolean}> = ({text, clean}) => (
  <AbsoluteFill>
    <div style={{position: 'absolute', top: clean ? SOURCES_TOP_CLEAN : CAPTION_Y - 70, left: 90, right: 130, textAlign: 'center',
      color: 'rgba(255,255,255,0.9)', fontFamily: BODY, fontWeight: 600, fontSize: 30,
      textShadow: '0 2px 8px rgba(0,0,0,0.95)'}}>{text}</div>
  </AbsoluteFill>
);

// closing card on a dimmed frame after the narration, so it never covers a face mid-story
const EndCard: React.FC<{brand: Brand}> = ({brand}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const s = spring({frame, fps, config: {damping: 14, stiffness: 220}});
  const dim = interpolate(frame, [0, 4], [0, 0.8], {extrapolateRight: 'clamp'});
  return (
    <AbsoluteFill style={{backgroundColor: `rgba(8,10,14,${dim})`, justifyContent: 'center', alignItems: 'center'}}>
      <div style={{transform: `scale(${0.7 + 0.3 * s})`, opacity: s, textAlign: 'center', marginTop: -120}}>
        <div style={{display: 'inline-block', background: brand.accent, color: brand.accent_text, fontFamily: HEAD,
          fontSize: 120, padding: '6px 40px', borderRadius: 18}}>{brand.name.toUpperCase()}</div>
        <div style={{fontFamily: HEAD, fontSize: 84, color: 'white', marginTop: 34}}>FOLLOW {brand.handle.toUpperCase()}</div>
        <div style={{fontFamily: BODY, fontWeight: 800, fontSize: 40, color: 'rgba(255,255,255,0.85)', marginTop: 14,
          letterSpacing: 2}}>DAILY NEWS IN 30 SECONDS</div>
      </div>
    </AbsoluteFill>
  );
};

// ------------------------------------------------------------------ audio
// Same curve as newsreels/render.py music_gain (the ffmpeg renderer), so both engines mix alike.
const MusicBed: React.FC<{t: Timeline}> = ({t}) => {
  const {fps} = useVideoConfig();
  const m = t.music!;
  const ramp = m.ramp ?? 0.25;
  const tail = m.tail ?? 1.4;
  const vol = (frame: number) => {
    const s = frame / fps;
    let near = Infinity;
    for (const [a, b] of t.speech) {
      if (s >= a - 0.1 && s <= b + 0.1) { near = 0; break; }
      near = Math.min(near, Math.abs(s - (a - 0.1)), Math.abs(s - (b + 0.1)));
    }
    let v = m.duck + (m.volume - m.duck) * Math.min(1, near / ramp);
    if (s > t.narrationEnd) v = Math.max(v, m.volume) * (1 + (tail - 1) * Math.min(1, (s - t.narrationEnd) / 0.3));
    const fadeIn = Math.min(1, s / 0.4);
    const fadeOut = Math.min(1, Math.max(0, (t.duration - s) / 0.6));
    return v * fadeIn * fadeOut;
  };
  return <Audio src={staticFile(m.src)} volume={vol} loop />;
};
