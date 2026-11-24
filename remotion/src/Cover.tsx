import React from 'react';
import {AbsoluteFill, Img, OffthreadVideo, staticFile} from 'remotion';
import {BODY, HEAD} from './fonts';
import {FramedShot, HeadlineWords} from './NewsReel';
import type {Shot, Timeline} from './types';

// The cover shows the shot newsreels/gates.py picked (t.cover: the event, a face or action, never a card, logo
// or chart when something better exists), framed exactly as in the reel (camera, crop track, split screen), so
// the subject is in the picture rather than lost to a centre crop. Older timelines: the first real photo/clip.
const coverShot = (t: Timeline): Shot | undefined => {
  const i = t.cover ? t.cover.shot : -1;
  const base = i >= 0 && i < t.shots.length ? t.shots[i]
    : t.shots.find((s) => s.kind !== 'card' && s.src && !s.graphic && s.fit !== 'contain')
      || t.shots.find((s) => s.kind !== 'card' && s.src) || t.shots[0];
  if (base && base.kind === 'video' && t.cover && i >= 0) {
    return {...base, trim: (base.trim || 0) + (t.cover.at || 0), transition: 'none'};
  }
  return base ? {...base, transition: 'none'} : base;
};

// Reel cover / thumbnail. Instagram's profile grid shows only the middle 3:4 (y 240-1680), so everything
// important sits inside that band.
export const Cover: React.FC<Timeline> = (t) => {
  const pick = coverShot(t);
  const hook = t.segments[0];
  const src = pick && pick.src ? staticFile(pick.src) : null;
  const [px, py] = pick?.pos || [0.5, 0.5];
  const plain = t.style !== 'bold';
  return (
    <AbsoluteFill style={{backgroundColor: '#0b0d12'}}>
      {src && pick && pick.px ? (
        <FramedShot shot={pick} zoom={(pick.zoom || [1, 1])[0]} p={0} opacity={1} />
      ) : src && pick && pick.kind === 'video' ? (
        <OffthreadVideo src={src} muted startFrom={Math.round((pick.trim || 0) * t.fps)}
          style={{width: '100%', height: '100%', objectFit: 'cover', objectPosition: `${px * 100}% ${py * 100}%`}} />
      ) : src ? (
        <Img src={src} style={{width: '100%', height: '100%', objectFit: 'cover', objectPosition: `${px * 100}% ${py * 100}%`}} />
      ) : null}
      <AbsoluteFill style={{background: 'linear-gradient(180deg, rgba(0,0,0,0.55) 0%, rgba(0,0,0,0.1) 30%, ' +
        'rgba(0,0,0,0.35) 55%, rgba(0,0,0,0.88) 85%, rgba(0,0,0,0.95) 100%)'}} />
      {plain ? (
        <>
          <div style={{position: 'absolute', top: 310, left: 72, fontFamily: BODY, color: 'white',
            textShadow: '0 2px 14px rgba(0,0,0,0.75)', display: 'flex', alignItems: 'baseline', gap: 12}}>
            <span style={{fontWeight: 800, fontSize: 44}}>{t.brand.name}</span>
            {t.kickerLabel ? <span style={{fontWeight: 600, fontSize: 36, opacity: 0.85}}>· {t.kickerLabel}</span> : null}
          </div>
          <div style={{position: 'absolute', left: 72, right: 100, bottom: 400, borderLeft: `8px solid ${t.brand.accent}`,
            paddingLeft: 26}}>
            <div style={{fontFamily: BODY, fontWeight: 800, fontSize: 104, lineHeight: 1.1, color: 'white',
              textShadow: '0 2px 18px rgba(0,0,0,0.8)', textWrap: 'balance'} as React.CSSProperties}>
              {hook?.onscreenPlain || hook?.onscreen || t.title}
            </div>
          </div>
        </>
      ) : (
        <>
          <div style={{position: 'absolute', top: 300, left: 70, display: 'flex', alignItems: 'center', gap: 18}}>
            <div style={{background: t.brand.accent, color: t.brand.accent_text, fontFamily: HEAD, fontSize: 52,
              padding: '6px 22px', borderRadius: 10}}>{t.brand.name.toUpperCase()}</div>
            {t.kicker ? <div style={{color: 'white', fontFamily: BODY, fontWeight: 800, fontSize: 38, letterSpacing: 4,
              textShadow: '0 2px 8px rgba(0,0,0,0.8)'}}>{t.kicker}</div> : null}
          </div>
          <div style={{position: 'absolute', left: 70, right: 90, bottom: 400}}>
            <HeadlineWords text={hook?.onscreen || t.title} size={150} brand={t.brand} frame={30} fps={t.fps} hook
              accentAll={false} />
          </div>
        </>
      )}
    </AbsoluteFill>
  );
};
