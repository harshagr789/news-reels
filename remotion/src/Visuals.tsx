import React from 'react';
import {AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import type {Brand, Visual, VisualItem} from './types';
import {BODY} from './fonts';

// Say/show overlays: the voice tells the story, these cards show the details at the moment they are named.
// They sit in the middle band (below the headline, above the captions) over a dimmed, still-moving shot.
const PANEL_TOP = 470;

const usePop = (delayFrames: number) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  return spring({frame: frame - delayFrames, fps, config: {damping: 15, stiffness: 170}});
};

export const VisualLayer: React.FC<{v: Visual; brand: Brand}> = ({v, brand}) => {
  const frame = useCurrentFrame();
  const {fps, durationInFrames} = useVideoConfig();
  const enter = spring({frame, fps, config: {damping: 18, stiffness: 160}});
  const exit = interpolate(frame, [durationInFrames - 7, durationInFrames], [1, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  const rel = (it: VisualItem) => Math.max(0, Math.round((it.at - v.start) * fps));
  const body = v.type === 'timeline' ? <TimelineSteps v={v} brand={brand} rel={rel} />
    : v.type === 'price' ? <PriceTags v={v} brand={brand} rel={rel} />
    : v.type === 'explain' ? <Explain v={v} brand={brand} />
    : <ListReveal v={v} brand={brand} rel={rel} />;
  return (
    <AbsoluteFill style={{backgroundColor: `rgba(6,8,12,${0.35 * enter * exit})`}}>
      <div style={{position: 'absolute', top: PANEL_TOP, left: 56, right: 56, opacity: enter * exit,
        transform: `translateY(${(1 - enter) * 40}px) scale(${0.96 + 0.04 * enter})`}}>
        <div style={{background: 'rgba(14,16,24,0.82)', borderRadius: 40, padding: '34px 38px 38px',
          backdropFilter: 'blur(14px)', boxShadow: '0 20px 60px rgba(0,0,0,0.45)',
          border: '1px solid rgba(255,255,255,0.08)'}}>
          {v.title ? (
            <div style={{fontFamily: BODY, fontWeight: 800, fontSize: 30, letterSpacing: 3, textTransform: 'uppercase',
              color: brand.accent, marginBottom: 22}}>{v.title}</div>
          ) : null}
          {body}
        </div>
      </div>
    </AbsoluteFill>
  );
};

const ListReveal: React.FC<{v: Visual; brand: Brand; rel: (it: VisualItem) => number}> = ({v, brand, rel}) => (
  <div style={{display: 'grid', gridTemplateColumns: v.items.length > 3 ? '1fr 1fr' : '1fr', gap: 18}}>
    {v.items.map((it, i) => <ListChip key={i} it={it} brand={brand} delay={rel(it)} />)}
  </div>
);

const ListChip: React.FC<{it: VisualItem; brand: Brand; delay: number}> = ({it, brand, delay}) => {
  const k = usePop(delay);
  const frame = useCurrentFrame();
  const flash = interpolate(frame - delay, [0, 4, 14], [0, 1, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
  return (
    <div style={{opacity: Math.min(1, k * 1.4), transform: `translateY(${(1 - k) * 24}px) scale(${0.9 + 0.1 * k})`,
      background: `rgba(255,255,255,${0.07 + 0.12 * flash})`, borderRadius: 22, padding: '20px 24px',
      borderLeft: `8px solid ${brand.accent}`}}>
      <div style={{fontFamily: BODY, fontWeight: 800, fontSize: 46, color: 'white', lineHeight: 1.1}}>{it.label}</div>
      {it.sub ? <div style={{fontFamily: BODY, fontWeight: 600, fontSize: 28, color: 'rgba(255,255,255,0.72)', marginTop: 6}}>{it.sub}</div> : null}
    </div>
  );
};

const TimelineSteps: React.FC<{v: Visual; brand: Brand; rel: (it: VisualItem) => number}> = ({v, brand, rel}) => {
  const frame = useCurrentFrame();
  return (
    <div style={{position: 'relative', paddingLeft: 8}}>
      {v.items.map((it, i) => {
        const d = rel(it);
        const k = spring({frame: frame - d, fps: 30, config: {damping: 15, stiffness: 170}});
        const line = i < v.items.length - 1
          ? interpolate(frame, [rel(v.items[i + 1]) - 8, rel(v.items[i + 1])], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'}) : 0;
        return (
          <div key={i} style={{display: 'flex', gap: 26, alignItems: 'flex-start', position: 'relative',
            paddingBottom: i < v.items.length - 1 ? 34 : 0, opacity: Math.min(1, k * 1.4),
            transform: `translateX(${(1 - k) * -30}px)`}}>
            <div style={{position: 'relative', width: 30, flex: '0 0 30px', display: 'flex', justifyContent: 'center'}}>
              <div style={{width: 30, height: 30, borderRadius: 15, marginTop: 14,
                background: it.muted ? 'transparent' : brand.accent, border: `5px solid ${brand.accent}`}} />
              {i < v.items.length - 1 ? (
                <div style={{position: 'absolute', top: 48, width: 5, height: `calc(${line * 100}% - 8px)`,
                  background: brand.accent, opacity: 0.7, borderRadius: 3}} />
              ) : null}
            </div>
            <div style={{flex: 1}}>
              <div style={{fontFamily: BODY, fontWeight: 800, fontSize: 32, letterSpacing: 2, color: brand.accent,
                textTransform: 'uppercase'}}>{it.value}</div>
              <div style={{fontFamily: BODY, fontWeight: 800, fontSize: 48, color: 'white', lineHeight: 1.12}}>{it.label}</div>
              {it.sub ? <div style={{fontFamily: BODY, fontWeight: 600, fontSize: 28, color: 'rgba(255,255,255,0.72)', marginTop: 4}}>{it.sub}</div> : null}
            </div>
          </div>
        );
      })}
    </div>
  );
};

function countUp(value: string, k: number): string {
  const m = value.match(/^(.*?)(\d[\d,]*(?:\.\d+)?)(.*)$/);
  if (!m) return value;
  const n = parseFloat(m[2].replace(/,/g, '')) * (1 - Math.pow(1 - k, 3));
  const dec = (m[2].split('.')[1] || '').length;
  const body = m[2].includes(',') ? Math.round(n).toLocaleString('en-IN') : n.toFixed(dec);
  return `${m[1]}${body}${m[3]}`;
}

const PriceTags: React.FC<{v: Visual; brand: Brand; rel: (it: VisualItem) => number}> = ({v, brand, rel}) => {
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  return (
    <div style={{display: 'flex', flexDirection: 'column', gap: 20}}>
      {v.items.map((it, i) => {
        const d = rel(it);
        const k = spring({frame: frame - d, fps, config: {damping: 15, stiffness: 170}});
        const c = interpolate(frame - d, [0, Math.round(0.55 * fps)], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'});
        return (
          <div key={i} style={{display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 20,
            background: 'rgba(255,255,255,0.07)', borderRadius: 24, padding: '22px 28px',
            opacity: Math.min(1, k * 1.4), transform: `translateX(${(1 - k) * 60}px)`}}>
            <div>
              <div style={{fontFamily: BODY, fontWeight: 800, fontSize: 44, color: 'white', lineHeight: 1.1}}>{it.label}</div>
              {it.sub ? <div style={{fontFamily: BODY, fontWeight: 600, fontSize: 26, color: 'rgba(255,255,255,0.7)', marginTop: 4}}>{it.sub}</div> : null}
            </div>
            <div style={{fontFamily: BODY, fontWeight: 800, fontSize: 64, color: brand.accent, whiteSpace: 'nowrap'}}>
              {countUp(it.value || '', c)}
            </div>
          </div>
        );
      })}
    </div>
  );
};

const Explain: React.FC<{v: Visual; brand: Brand}> = ({v, brand}) => (
  <div style={{fontFamily: BODY, fontWeight: 700, fontSize: 46, color: 'white', lineHeight: 1.25}}>{v.text}</div>
);
