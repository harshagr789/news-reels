import React from 'react';
import {Composition} from 'remotion';
import {NewsReel} from './NewsReel';
import type {Timeline} from './types';

const sample: Timeline = {
  fps: 30,
  width: 1080,
  height: 1920,
  durationInFrames: 150,
  duration: 5,
  brand: {name: 'NewsBuddy', handle: '@newsbuddy', accent: '#FFD400', accent_text: '#111111'},
  kicker: 'SAMPLE',
  title: 'Sample reel',
  audio: null,
  segments: [
    {role: 'hook', start: 0, end: 2.5, onscreen: 'This is the hook', text: 'This is the hook.',
      media: {kind: 'card', src: null, credit: '', motion: 'zoom-in'}},
    {role: 'outro', start: 2.5, end: 5, onscreen: 'What do you think?', text: 'What do you think?',
      media: {kind: 'card', src: null, credit: '', motion: 'zoom-out'}},
  ],
  captions: [
    {start: 0.2, end: 2.4, seg: 0, words: [
      {text: 'This', start: 0.2, end: 0.5}, {text: 'is', start: 0.5, end: 0.7},
      {text: 'the', start: 0.7, end: 0.9}]},
  ],
  sourcesLine: 'Sources: Example',
};

export const Root: React.FC = () => (
  <Composition
    id="NewsReel"
    component={NewsReel}
    defaultProps={sample}
    durationInFrames={sample.durationInFrames}
    fps={sample.fps}
    width={sample.width}
    height={sample.height}
    calculateMetadata={({props}) => ({
      durationInFrames: props.durationInFrames,
      fps: props.fps,
      width: props.width,
      height: props.height,
    })}
  />
);
