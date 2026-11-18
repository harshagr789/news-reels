import React from 'react';
import {Composition} from 'remotion';
import {ClipReel} from './ClipReel';
import type {ClipTimeline} from './clipTypes';

const sample: ClipTimeline = {
  fps: 30,
  width: 1080,
  height: 1920,
  duration: 6,
  durationInFrames: 180,
  video: {src: 'clip.mp4', width: 1920, height: 1080},
  layout: 'crop',
  track: [[0, 0.5]],
  headline: {text: '‘This is a sample quote’: A sample speaker on a sample topic', kicker: 'INTERVIEW', end: 3.4,
    position: 'bottom'},
  tag: ['Sample via YouTube', 'Nov. 18, 2026'],
  credit: 'Video: Sample',
  captions: [{start: 3.4, end: 5.5, text: 'And this is what the subtitles look like after the headline.'}],
};

export const ClipRoot: React.FC = () => (
  <Composition id="ClipReel" component={ClipReel} defaultProps={sample} durationInFrames={sample.durationInFrames}
    fps={sample.fps} width={sample.width} height={sample.height}
    calculateMetadata={({props}) => ({durationInFrames: props.durationInFrames, fps: props.fps, width: props.width,
      height: props.height})} />
);
