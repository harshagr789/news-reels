import React from 'react';
import {Composition} from 'remotion';
import {Cover} from './Cover';
import {NewsReel} from './NewsReel';
import type {Timeline} from './types';

const sample: Timeline = {
  fps: 30,
  width: 1080,
  height: 1920,
  durationInFrames: 150,
  duration: 5,
  narrationEnd: 3.5,
  brand: {name: 'NewsBuddy', handle: '@newsbuddy', accent: '#FFD400', accent_text: '#111111'},
  kicker: 'SAMPLE',
  badge: 'JUST IN',
  title: 'Sample reel',
  audio: null,
  segments: [
    {role: 'hook', start: 0, end: 1.8, onscreen: 'This is the hook', text: 'This is the hook.',
      stat: {value: '6.1%', label: 'Sample stat', direction: 'up', at: 0.4}},
    {role: 'outro', start: 1.8, end: 3.5, onscreen: 'What do you think?', text: 'What do you think?'},
  ],
  shots: [
    {kind: 'card', src: null, credit: '', start: 0, end: 1.8, seg: 0, transition: 'none'},
    {kind: 'card', src: null, credit: '', start: 1.8, end: 5, seg: 1, transition: 'fade'},
  ],
  captions: [
    {start: 0.2, end: 1.6, seg: 0, words: [
      {text: 'This', start: 0.2, end: 0.5}, {text: 'is', start: 0.5, end: 0.7}, {text: 'the', start: 0.7, end: 0.9}]},
  ],
  speech: [[0.2, 1.6], [2.0, 3.3]],
  music: null,
  sfx: [],
  sourcesLine: 'Sources: Example',
};

const meta = ({props}: {props: Timeline}) => ({
  durationInFrames: props.durationInFrames,
  fps: props.fps,
  width: props.width,
  height: props.height,
});

export const Root: React.FC = () => (
  <>
    <Composition id="NewsReel" component={NewsReel} defaultProps={sample} durationInFrames={sample.durationInFrames}
      fps={sample.fps} width={sample.width} height={sample.height} calculateMetadata={meta} />
    <Composition id="Cover" component={Cover} defaultProps={sample} durationInFrames={1} fps={sample.fps}
      width={sample.width} height={sample.height}
      calculateMetadata={({props}) => ({...meta({props}), durationInFrames: 1})} />
  </>
);
