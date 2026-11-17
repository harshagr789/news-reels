export type Motion = 'zoom-in' | 'zoom-out' | 'pan-left' | 'pan-right';

export type Media = {
  kind: 'image' | 'video' | 'card';
  src: string | null;
  credit: string;
  rights?: string;
  duration?: number | null;
  motion: Motion;
  loop?: boolean;
  fit?: 'cover' | 'blur-fill';
};

export type Segment = {
  role: 'hook' | 'beat' | 'outro';
  start: number;
  end: number;
  onscreen: string;
  text: string;
  media: Media;
};

export type Word = {text: string; start: number; end: number};
export type Caption = {start: number; end: number; seg: number; words: Word[]};

export type Brand = {name: string; handle: string; accent: string; accent_text: string};

export type Timeline = {
  fps: number;
  width: number;
  height: number;
  durationInFrames: number;
  duration: number;
  brand: Brand;
  kicker: string;
  title: string;
  audio: string | null;
  segments: Segment[];
  captions: Caption[];
  sourcesLine: string;
};
