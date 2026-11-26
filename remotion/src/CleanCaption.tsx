import React from 'react';
import {AbsoluteFill, interpolate, useCurrentFrame} from 'remotion';
import type {Caption} from './types';
import {CAPTION} from './captionFont';

// "Clean" subtitles (render.caption_style: clean): bold white text with a dark outline drawn under the fill and a
// soft shadow, no box. newsreels/captions.py places each line (`top`): bottom edge at 1540 by default, above the
// head when a face reaches that low, 80 px under a letterboxed picture; `backing` = the picture behind it is dark
// and cluttered, so the line gets a soft dark backing.
export const CAPTION_BOTTOM = 1540;
const DEFAULT_TOP = CAPTION_BOTTOM - (52 * 1.42 + 14);
// the optional "Sources: ..." line on the closing segment: just above a two-line subtitle at the bottom
export const SOURCES_TOP_CLEAN = Math.round(CAPTION_BOTTOM - (2 * 52 * 1.42 + 14) - 52);
const OUTLINE: React.CSSProperties = {WebkitTextStroke: '9px rgba(0,0,0,0.92)', paintOrder: 'stroke fill',
  textShadow: '0 4px 18px rgba(0,0,0,0.55)'} as React.CSSProperties;
const BACKING: React.CSSProperties = {background: 'rgba(0,0,0,0.8)', padding: '6px 20px', borderRadius: 14,
  boxDecorationBreak: 'clone', WebkitBoxDecorationBreak: 'clone'} as React.CSSProperties;

export const CleanCaption: React.FC<{c: Caption}> = ({c}) => {
  const frame = useCurrentFrame();
  const k = interpolate(frame, [0, 3], [0, 1], {extrapolateRight: 'clamp'});  // fade in, no fade-out
  return (
    <AbsoluteFill>
      <div style={{position: 'absolute', top: typeof c.top === 'number' ? c.top : DEFAULT_TOP, left: 70, right: 70,
        textAlign: 'center', opacity: k, textWrap: 'balance'} as React.CSSProperties}>
        <span style={{fontFamily: CAPTION, fontWeight: 700, fontSize: 52, lineHeight: 1.3, color: '#FFFFFF', ...OUTLINE,
          ...(c.backing ? BACKING : {})}}>
          {c.words.map((w) => w.text).join(' ')}
        </span>
      </div>
    </AbsoluteFill>
  );
};
