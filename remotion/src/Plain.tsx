import React from 'react';
import {AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import type {Brand, Caption, Segment, Stat, Timeline} from './types';
import {BODY} from './fonts';
import {SOURCES_TOP_CLEAN} from './CleanCaption';

// "Plain" look: calm sentence-case text, one readable phrase at a time, no boxes per word, no credits.
const HEADLINE_TOP = 210;
const STAT_TOP = 820;
const CAPTION_Y = 1150;
const SHADOW = '0 2px 14px rgba(0,0,0,0.75)';

export const PlainTopBar: React.FC<{t: Timeline}> = ({t}) => {
  const frame = useCurrentFrame();
  const w = interpolate(frame, [0, t.durationInFrames], [0, 100], {extrapolateRight: 'clamp'});
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', top: 0, left: 0, height: 6, width: `${w}%`, background: 'rgba(255,255,255,0.85)'}} />
      <div style={{position: 'absolute', top: 112, left: 72, fontFamily: BODY, color: 'white', textShadow: SHADOW,
        display: 'flex', alignItems: 'baseline', gap: 12}}>
        <span style={{fontWeight: 800, fontSize: 36}}>{t.brand.name}</span>
        {t.kickerLabel ? <span style={{fontWeight: 600, fontSize: 30, opacity: 0.8}}>· {t.kickerLabel}</span> : null}
      </div>
    </AbsoluteFill>
  );
};

export const PlainHeadline: React.FC<{seg: Segment; brand: Brand; badge: string; text: string}> = ({seg, brand, badge, text}) => {
  const frame = useCurrentFrame();
  const hook = seg.role === 'hook';
  const k = hook ? 1 : interpolate(frame, [0, 6], [0, 1], {extrapolateRight: 'clamp'});
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', top: HEADLINE_TOP, left: 72, right: 120, opacity: k,
        transform: `translateY(${(1 - k) * 10}px)`}}>
        {hook && badge ? (
          <div style={{display: 'inline-flex', alignItems: 'center', gap: 10, fontFamily: BODY, fontWeight: 700,
            fontSize: 28, color: 'white', marginBottom: 14, textShadow: SHADOW}}>
            <span style={{width: 14, height: 14, borderRadius: 7, background: '#FF3B30', display: 'inline-block'}} />
            Just in
          </div>
        ) : null}
        <div style={{borderLeft: `6px solid ${brand.accent}`, paddingLeft: 22}}>
          <div style={{fontFamily: BODY, fontWeight: 800, fontSize: hook ? 82 : 72, lineHeight: 1.14, color: 'white',
            textShadow: SHADOW, textWrap: 'balance'} as React.CSSProperties}>{text}</div>
        </div>
      </div>
    </AbsoluteFill>
  );
};

function parseStat(v: string) {
  const m = v.match(/^(.*?)(\d[\d,]*(?:\.\d+)?)(.*)$/);
  if (!m) return null;
  return {prefix: m[1], num: parseFloat(m[2].replace(/,/g, '')), decimals: (m[2].split('.')[1] || '').length,
    commas: m[2].includes(','), suffix: m[3]};
}

export const PlainStat: React.FC<{stat: Stat}> = ({stat}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const pop = spring({frame, fps, config: {damping: 16, stiffness: 200}});
  const ps = parseStat(stat.value);
  const isYear = !!ps && Number.isInteger(ps.num) && ps.num >= 1900 && ps.num <= 2100 && !ps.commas;
  let shown = stat.value;
  if (ps && !isYear) {
    const k = interpolate(frame, [0, Math.round(0.45 * fps)], [0, 1], {extrapolateRight: 'clamp'});
    const n = ps.num * (1 - Math.pow(1 - k, 3));
    const body = ps.commas
      ? n.toLocaleString('en-US', {minimumFractionDigits: ps.decimals, maximumFractionDigits: ps.decimals})
      : n.toFixed(ps.decimals);
    shown = `${ps.prefix}${body}${ps.suffix}`;
  }
  const arrow = stat.direction === 'up' ? '\u2191' : stat.direction === 'down' ? '\u2193' : '';
  const arrowColor = stat.direction === 'up' ? '#34D399' : '#F87171';
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', top: stat.top ?? STAT_TOP, left: 0, right: 0, display: 'flex', justifyContent: 'center',
        opacity: Math.min(1, pop * 1.3), transform: `translateY(${(1 - pop) * 16}px)`}}>
        <div style={{background: 'rgba(0,0,0,0.55)', borderRadius: 24, padding: '14px 40px 18px', textAlign: 'center'}}>
          <div style={{fontFamily: BODY, fontWeight: 800, fontSize: 104, color: 'white', lineHeight: 1.05}}>
            {arrow ? <span style={{color: arrowColor, marginRight: 14}}>{arrow}</span> : null}{shown}
          </div>
          {stat.label ? (
            <div style={{fontFamily: BODY, fontWeight: 600, fontSize: 34, color: 'rgba(255,255,255,0.85)', marginTop: 2}}>
              {stat.label}
            </div>
          ) : null}
        </div>
      </div>
    </AbsoluteFill>
  );
};

export const PlainCaption: React.FC<{c: Caption}> = ({c}) => {
  const frame = useCurrentFrame();
  const k = interpolate(frame, [0, 4], [0, 1], {extrapolateRight: 'clamp'});
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', top: CAPTION_Y, left: 80, right: 130, display: 'flex', justifyContent: 'center',
        opacity: k}}>
        <div style={{background: 'rgba(0,0,0,0.5)', borderRadius: 16, padding: '10px 22px', fontFamily: BODY,
          fontWeight: 700, fontSize: 54, lineHeight: 1.2, color: 'white', textAlign: 'center',
          textWrap: 'balance'} as React.CSSProperties}>
          {c.words.map((w) => w.text).join(' ')}
        </div>
      </div>
    </AbsoluteFill>
  );
};

// "Sources: ..." on the closing segment (render.sources_on_screen): above the captions
export const PlainSources: React.FC<{text: string; clean?: boolean}> = ({text, clean}) => (
  <AbsoluteFill>
    <div style={{position: 'absolute', top: clean ? SOURCES_TOP_CLEAN : CAPTION_Y - 66, left: 90, right: 130, textAlign: 'center',
      color: 'rgba(255,255,255,0.85)', fontFamily: BODY, fontWeight: 500, fontSize: 28, textShadow: SHADOW}}>{text}</div>
  </AbsoluteFill>
);

export const PlainEndCard: React.FC<{brand: Brand}> = ({brand}) => {
  const frame = useCurrentFrame();
  const dim = interpolate(frame, [0, 4], [0, 0.82], {extrapolateRight: 'clamp'});
  const k = interpolate(frame, [2, 10], [0, 1], {extrapolateRight: 'clamp', extrapolateLeft: 'clamp'});
  return (
    <AbsoluteFill style={{backgroundColor: `rgba(8,10,14,${dim})`, justifyContent: 'center', alignItems: 'center'}}>
      <div style={{opacity: k, transform: `translateY(${(1 - k) * 12}px)`, textAlign: 'center', marginTop: -120,
        fontFamily: BODY, color: 'white'}}>
        <div style={{fontWeight: 800, fontSize: 92}}>{brand.name}</div>
        <div style={{fontWeight: 600, fontSize: 44, opacity: 0.9, marginTop: 10}}>Follow for daily news in 30 seconds</div>
        <div style={{width: 120, height: 6, background: brand.accent, borderRadius: 3, margin: '28px auto 0'}} />
      </div>
    </AbsoluteFill>
  );
};
