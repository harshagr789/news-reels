import React, {useEffect, useRef, useState} from 'react';
import {AbsoluteFill, Easing, continueRender, delayRender, interpolate, spring, useCurrentFrame, useVideoConfig} from 'remotion';
import * as maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import {length as turfLength, lineSliceAlong, lineString} from '@turf/turf';
import type {Brand, MapCam, MapSpec, Shot} from './types';
import {BODY} from './fonts';

// Locator map shot (MapLibre, no API key). The camera is a pure function of time; markers, routes and labels
// are drawn over the map with the same Web-Mercator projection, so they stay locked to it on every frame.
// Kept at regional zoom on purpose: international borders (and disputed ones) stay out of frame.

const W = 1080;
const H = 1920;
// where the framed bounds go: between the headline and the captions
const RECT = {x0: 90, y0: 470, x1: 990, y1: 1080};
const STYLE = 'https://tiles.openfreemap.org/styles/dark';
const KEEP_SYMBOLS = new Set(['place_state', 'water_name']);
const HIDE = /^(landcover|landuse|building|aeroway|railway|road_|highway_path|highway_minor|boundary_country|boundary_disputed)/;
// a map that cannot load (no network, tile server down) must not fail the render: the overlays still show
const LOAD_GIVE_UP_MS = 45000;
const FRAME_GIVE_UP_MS = 15000;
const SHADOW = '0 2px 10px rgba(0,0,0,0.9)';

type Merc = [number, number];
const toMerc = ([lng, lat]: [number, number]): Merc => {
  const phi = (lat * Math.PI) / 180;
  return [(lng + 180) / 360, (1 - Math.log(Math.tan(Math.PI / 4 + phi / 2)) / Math.PI) / 2];
};
const fromMerc = ([x, y]: Merc): [number, number] => {
  const lat = (Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180) / Math.PI;
  return [x * 360 - 180, lat];
};

type Camera = {c: Merc; z: number};

const fit = (cam: MapCam): Camera => {
  const [w, s, e, n] = cam.bounds;
  const [x0, y1] = toMerc([w, n]);
  const [x1, y0b] = toMerc([e, s]);
  const bw = x1 - x0;
  const bh = y0b - y1;
  const world = Math.min((RECT.x1 - RECT.x0) / bw, (RECT.y1 - RECT.y0) / bh);
  const cx = (x0 + x1) / 2 + (W / 2 - (RECT.x0 + RECT.x1) / 2) / world;
  const cy = (y1 + y0b) / 2 + (H / 2 - (RECT.y0 + RECT.y1) / 2) / world;
  return {c: [cx, cy], z: Math.log2(world / 512)};
};

const ease = Easing.inOut(Easing.cubic);

// camera at time t (reel seconds): each key eases in from the previous camera over `dur`, then drifts in slowly
const cameraAt = (cams: MapCam[], t: number): Camera => {
  let i = 0;
  while (i + 1 < cams.length && cams[i + 1].at <= t) i++;
  const k = cams[i];
  const target = fit(k);
  const held = Math.max(0, t - (k.at + (k.dur || 0)));
  const drifted = {c: target.c, z: target.z + (k.drift ?? 0.02) * held};
  if (i === 0 || !k.dur || t >= k.at + k.dur) return drifted;
  const from = cameraAt(cams.slice(0, i), k.at);
  const p = ease(Math.min(1, Math.max(0, (t - k.at) / k.dur)));
  return {c: [from.c[0] + (target.c[0] - from.c[0]) * p, from.c[1] + (target.c[1] - from.c[1]) * p],
    z: from.z + (target.z - from.z) * p};
};

const project = (cam: Camera, ll: [number, number]): [number, number] => {
  const world = 512 * Math.pow(2, cam.z);
  const [x, y] = toMerc(ll);
  return [W / 2 + (x - cam.c[0]) * world, H / 2 + (y - cam.c[1]) * world];
};

let workerSet = false;

export const MapShot: React.FC<{shot: Shot; brand: Brand; opacity: number}> = ({shot, brand, opacity}) => {
  const spec = shot.map as MapSpec;
  const frame = useCurrentFrame();
  const {fps} = useVideoConfig();
  const t = shot.start + frame / fps;
  const cam = cameraAt(spec.cams, t);
  const ref = useRef<HTMLDivElement>(null);
  const [map, setMap] = useState<maplibregl.Map | null>(null);
  const [loading] = useState(() => delayRender('Loading map', {timeoutInMilliseconds: 90000}));
  const [failed, setFailed] = useState(false);
  const camRef = useRef(cam);
  camRef.current = cam;

  useEffect(() => {
    if (!ref.current) return;
    if (!workerSet) {
      maplibregl.setWorkerUrl(URL.createObjectURL(new Blob(
        [`import "https://unpkg.com/maplibre-gl@${maplibregl.getVersion()}/dist/maplibre-gl-worker.mjs";`],
        {type: 'text/javascript'})));
      workerSet = true;
    }
    let settled = false;
    const giveUp = setTimeout(() => {
      if (settled) return;
      settled = true;
      console.warn('map did not load; rendering the overlays without it');
      setFailed(true);
      continueRender(loading);
    }, LOAD_GIVE_UP_MS);
    const c0 = camRef.current;
    const m = new maplibregl.Map({container: ref.current, style: spec.style || STYLE, center: fromMerc(c0.c),
      zoom: c0.z, interactive: false, attributionControl: false, fadeDuration: 0, pixelRatio: 1,
      canvasContextAttributes: {preserveDrawingBuffer: true}});
    m.on('load', () => {
      for (const l of m.getStyle().layers) {
        // our own labels replace the basemap's towns and road names; states and seas stay for context.
        // land cover is generalised into blocky patches at regional zoom, and railways would read as the route
        if ((l.type === 'symbol' && !KEEP_SYMBOLS.has(l.id)) || HIDE.test(l.id)) {
          m.setLayoutProperty(l.id, 'visibility', 'none');
        }
      }
      // lift the very dark basemap so land, sea and state borders read on a phone
      m.setPaintProperty('background', 'background-color', '#262f3d');
      m.setPaintProperty('water', 'fill-color', '#0d1b2e');
      m.setPaintProperty('waterway', 'line-color', '#0d1b2e');
      for (const id of ['highway_major_inner', 'highway_major_subtle', 'highway_motorway_inner', 'highway_motorway_subtle']) {
        if (m.getLayer(id)) m.setPaintProperty(id, 'line-color', 'rgba(255,255,255,0.10)');
      }
      for (const id of ['highway_major_casing', 'highway_motorway_casing']) {
        if (m.getLayer(id)) m.setLayoutProperty(id, 'visibility', 'none');
      }
      if (m.getLayer('boundary_state') && spec.hideStates) {
        m.setLayoutProperty('boundary_state', 'visibility', 'none');
      } else if (m.getLayer('boundary_state')) {
        m.setPaintProperty('boundary_state', 'line-color', 'rgba(255,255,255,0.45)');
        m.setPaintProperty('boundary_state', 'line-width', 2.5);
      }
      if (m.getLayer('place_state')) {
        m.setPaintProperty('place_state', 'text-color', 'rgba(255,255,255,0.55)');
        m.setLayoutProperty('place_state', 'text-size', 30);
      }
      if (m.getLayer('water_name')) {
        m.setPaintProperty('water_name', 'text-color', 'rgba(150,185,230,0.7)');
        m.setLayoutProperty('water_name', 'text-size', 30);
      }
      const now = camRef.current;
      m.jumpTo({center: fromMerc(now.c), zoom: now.z});
      m.once('idle', () => {
        if (settled) return;
        settled = true;
        clearTimeout(giveUp);
        setMap(m);
        continueRender(loading);
      });
    });
    m.on('error', (e) => console.warn('map error', e?.error?.message));
  }, []);  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!map) return;
    const h = delayRender(`Map frame ${frame}`, {timeoutInMilliseconds: 60000});
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      continueRender(h);
    };
    const giveUp = setTimeout(finish, FRAME_GIVE_UP_MS);
    map.jumpTo({center: fromMerc(cam.c), zoom: cam.z});
    map.once('idle', () => {
      clearTimeout(giveUp);
      finish();
    });
    map.triggerRepaint();
  }, [map, frame]);  // eslint-disable-line react-hooks/exhaustive-deps

  const pop = (at: number) => spring({frame: Math.round((t - at) * fps), fps, config: {damping: 14, stiffness: 180}});

  return (
    <AbsoluteFill style={{opacity, backgroundColor: '#0e1116'}}>
      <div ref={ref} style={{position: 'absolute', width: W, height: H, visibility: failed ? 'hidden' : 'visible'}} />
      <svg width={W} height={H} style={{position: 'absolute', left: 0, top: 0}}>
        {spec.lines.map((ln, i) => {
          const p = interpolate(t, [ln.from, ln.to], [0, 1], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp',
            easing: Easing.inOut(Easing.quad)});
          if (p <= 0) return null;
          const full = lineString(ln.coords);
          const part = p >= 1 ? full : lineSliceAlong(full, 0, Math.max(0.001, turfLength(full) * p));
          const d = part.geometry.coordinates.map((ll, j) => {
            const [x, y] = project(cam, ll as [number, number]);
            return `${j ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)}`;
          }).join(' ');
          const color = ln.color === 'accent' ? brand.accent : 'white';
          const w = ln.width ?? 9;
          return (
            <g key={i}>
              <path d={d} fill="none" stroke="rgba(0,0,0,0.65)" strokeWidth={w + 8} strokeLinecap="round" strokeLinejoin="round" />
              <path d={d} fill="none" stroke={color} strokeWidth={w} strokeLinecap="round" strokeLinejoin="round" />
            </g>
          );
        })}
      </svg>
      {spec.places.map((pl, i) => {
        const k = pop(pl.at);
        const out = pl.until !== undefined
          ? interpolate(t, [pl.until - 0.25, pl.until], [1, 0], {extrapolateLeft: 'clamp', extrapolateRight: 'clamp'}) : 1;
        if (k <= 0.001 || out <= 0.001) return null;
        const [x, y] = project(cam, pl.lnglat);
        const right = (pl.side || 'right') === 'right';
        return (
          <div key={i} style={{position: 'absolute', left: x, top: y, opacity: Math.min(1, k * 1.5) * out}}>
            <div style={{position: 'absolute', left: -14, top: -14, width: 28, height: 28, borderRadius: 14,
              background: pl.accent ? brand.accent : 'white', border: '5px solid #0e1116',
              transform: `scale(${0.4 + 0.6 * k})`}} />
            <div style={{position: 'absolute', top: -30, [right ? 'left' : 'right']: 30, whiteSpace: 'nowrap',
              fontFamily: BODY, fontWeight: 800, fontSize: 46, color: 'white', textShadow: SHADOW,
              transform: `translateX(${(1 - k) * (right ? -14 : 14)}px)`}}>
              {pl.name}
            </div>
          </div>
        );
      })}
      {spec.tags?.map((tg, i) => {
        const k = pop(tg.at);
        if (k <= 0.001) return null;
        const [x, y] = project(cam, tg.lnglat);
        return (
          <div key={`t${i}`} style={{position: 'absolute', left: x + (tg.dx ?? 0), top: y + (tg.dy ?? 0), opacity: Math.min(1, k * 1.5),
            transform: `translate(-50%, -50%) scale(${0.85 + 0.15 * k})`, whiteSpace: 'nowrap',
            background: tg.accent ? brand.accent : 'rgba(255,255,255,0.92)', color: tg.accent ? brand.accent_text : '#111',
            fontFamily: BODY, fontWeight: 800, fontSize: 34, padding: '6px 16px', borderRadius: 10}}>
            {tg.text}
          </div>
        );
      })}
      <div style={{position: 'absolute', left: 90, top: 1094, fontFamily: BODY, fontWeight: 500, fontSize: 20,
        color: 'rgba(255,255,255,0.6)', textShadow: SHADOW}}>
        {spec.note ? `${spec.note} · ` : ''}© OpenFreeMap · © OpenMapTiles · © OpenStreetMap contributors
      </div>
    </AbsoluteFill>
  );
};
