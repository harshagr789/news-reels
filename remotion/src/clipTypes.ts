export type ClipCaption = {start: number; end: number; text: string};

export type SceneMode = 'crop' | 'contain' | 'fill' | 'stack' | 'slide' | 'broll';

export type ClipTimeline = {
  fps: number;
  width: number;
  height: number;
  duration: number;
  durationInFrames: number;
  coverFrame?: number; // frame used for cover.jpg (speaker on screen under the headline)
  video: {src: string; width: number; height: number};
  // true: `video` is the finished 1080x1920 picture (cut from the source in Python: crops, stacks, slides, masks)
  // and is shown as it is; the scene modes then only place the headline and subtitles. Optional (old timelines).
  picture?: boolean;
  source?: {width: number; height: number}; // the source footage's size (for the whole-frame box)
  // crop: full-bleed 9:16 window that follows `track`; contain: whole frame over a blurred copy; fill: already vertical
  layout: 'crop' | 'contain' | 'fill';
  // per camera shot: [start s, end s, mode]; optional. crop/broll: full-bleed window (broll = faceless footage);
  // contain: whole frame (charts, slides); stack: two people, top and bottom; slide: the slide on top, the speaker
  // below. Without `picture`, stack/slide/broll are drawn as crop.
  scenes?: [number, number, SceneMode][];
  track: [number, number][]; // [seconds, crop centre x (0-1 of the source width)]
  headline: {text: string; kicker: string; end: number; position: 'top' | 'bottom'};
  tag: string[]; // top-right lines shown with the headline, e.g. ["NVIDIA via YouTube", "Nov. 14, 2026"]
  credit: string; // small credit after the headline ('' = none)
  captions: ClipCaption[];
  // source pop-ups/banners covered by a dark band at the picture's edge, in reel seconds; optional
  masks?: {from: number; to: number; edge: 'top' | 'bottom'; share: number}[];
};
