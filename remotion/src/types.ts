export type Shot = {
  kind: 'image' | 'video' | 'card';
  src: string | null;
  credit: string;
  start: number;
  end: number;
  seg: number;
  media?: string;
  transition: 'none' | 'cut' | 'fade';
  fit?: 'cover' | 'contain';
  pos?: [number, number];
  origin?: [number, number];
  zoom?: [number, number];
  panX?: [number, number];
  trim?: number;
  loop?: boolean;
  clipLen?: number;
  style?: string;
  graphic?: boolean;
  compact?: boolean;
};

export type Stat = {value: string; label: string; direction: 'up' | 'down' | 'none'; at: number};

export type Segment = {
  role: 'hook' | 'beat' | 'outro';
  start: number;
  end: number;
  onscreen: string;
  onscreenPlain?: string;
  text: string;
  stat?: Stat;
};

export type Word = {text: string; start: number; end: number};
export type Caption = {start: number; end: number; seg: number; words: Word[]};
export type Brand = {name: string; handle: string; accent: string; accent_text: string};
export type Music = {src: string; volume: number; duck: number; label?: string};
export type Sfx = {at: number; src: string; volume: number};

export type VisualItem = {label: string; value?: string; sub?: string; muted?: boolean; at: number};
export type Visual = {type: 'list' | 'timeline' | 'price' | 'explain'; title: string; text?: string; items: VisualItem[];
  start: number; end: number; seg: number};

export type Timeline = {
  version?: number;
  style?: 'plain' | 'bold';
  showCredits?: boolean;
  punch?: number;
  kickerLabel?: string;
  fps: number;
  width: number;
  height: number;
  durationInFrames: number;
  duration: number;
  narrationEnd: number;
  theme?: string;
  brand: Brand;
  kicker: string;
  badge: string;
  title: string;
  audio: string | null;
  segments: Segment[];
  shots: Shot[];
  captions: Caption[];
  visuals?: Visual[];
  speech: [number, number][];
  music: Music | null;
  sfx: Sfx[];
  sourcesLine: string;
  warnings?: string[];
};
