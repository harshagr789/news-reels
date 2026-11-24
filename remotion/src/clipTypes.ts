export type ClipCaption = {start: number; end: number; text: string};

export type ClipTimeline = {
  fps: number;
  width: number;
  height: number;
  duration: number;
  durationInFrames: number;
  coverFrame?: number; // frame used for cover.jpg (speaker on screen under the headline)
  video: {src: string; width: number; height: number};
  // crop: full-bleed 9:16 window that follows `track`; contain: whole frame over a blurred copy; fill: already vertical
  layout: 'crop' | 'contain' | 'fill';
  // per camera shot: [start s, end s, 'crop' | 'contain'] (charts/wide shots show the whole frame); optional
  scenes?: [number, number, 'crop' | 'contain'][];
  track: [number, number][]; // [seconds, crop centre x (0-1 of the source width)]
  headline: {text: string; kicker: string; end: number; position: 'top' | 'bottom'};
  tag: string[]; // top-right lines shown with the headline, e.g. ["NVIDIA via YouTube", "Nov. 14, 2026"]
  credit: string; // small credit after the headline ('' = none)
  captions: ClipCaption[];
  // source pop-ups/banners covered by a dark band at the picture's edge, in reel seconds; optional
  masks?: {from: number; to: number; edge: 'top' | 'bottom'; share: number}[];
};
