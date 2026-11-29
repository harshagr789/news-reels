/** Box in source coordinates: [x0, y0, x1, y1] as fractions of the source frame. */
export type Box = [number, number, number, number];

/** One stack panel (1080x960, top then bottom): camera centre (source fractions) and zoom over the cover scale. */
export type Panel = {cam: [number, number]; zoom: number};

/**
 * Framing (newsreels/reframe.py, timeline.py). Shots with `px` use exact framing; older timelines fall back to
 * pos/origin/panX (CSS object-position + transform-origin).
 * - px: source size [w, h]; box: usable picture (letterbox, tickers, flat borders outside it, never shown).
 * - cover: `cam` [[x, y] at start, [x, y] at end] for photos, or `track` [[t, x, y], ...] for clips: the centre
 *   of the view in source fractions; t is source time (trim + elapsed, wrapping when the clip loops). The view
 *   is the box scaled to fill 1080x1920 times `zoom` (interpolated start -> end), its centre clamped so the view
 *   never leaves the box.
 * - contain: the whole box fitted in `view` [x, y, w, h] (output pixels) over a blurred copy, or over the flat
 *   colour `bg` (product shots).
 * - stack: two cover views of 1080x960 (top/bottom), one per entry of `panels`.
 */
/** Map shot camera key: from `at` (reel seconds) it eases over `dur` s to frame `bounds` [west, south, east, north]
 * between the headline and the captions, then zooms in by `drift` zoom levels per second. */
export type MapCam = {at: number; dur?: number; bounds: [number, number, number, number]; drift?: number};
/** A place marker ([lng, lat]) that pops in at `at`; `accent` colours the dot, `side` puts the label left/right. */
export type MapPlace = {name: string; lnglat: [number, number]; at: number; accent?: boolean; side?: 'left' | 'right';
  until?: number};
/** A route drawn from its first to its last point between `from` and `to` (reel seconds). */
export type MapLine = {coords: [number, number][]; from: number; to: number; color?: 'accent' | 'white'; width?: number};
export type MapTag = {text: string; lnglat: [number, number]; at: number; accent?: boolean; dx?: number; dy?: number};
/** hideStates: state borders off (the frame reaches disputed areas); country borders are never drawn. */
export type MapSpec = {style?: string; cams: MapCam[]; places: MapPlace[]; lines: MapLine[]; tags?: MapTag[];
  note?: string; hideStates?: boolean};

/** Burned-in source text to blur: `box` [x0, y0, x1, y1] in source fractions, `from`/`to` in source seconds. */
export type Mask = {from: number; to: number; box: Box};
/** Lift for a dark item (@remotion/effects colorCorrection): exposure in stops, shadows -1..1. */
export type Grade = {exposure: number; shadows: number};
/** Lower third (remotion Elements): a person (name + role), a place (+ detail) or a bare tag ("File footage"),
 * from `at` to `until` (reel s). */
export type Label = {kind: 'person' | 'place' | 'tag'; title: string; sub?: string; at: number; until: number};

export type Shot = {
  kind: 'image' | 'video' | 'card' | 'map';
  map?: MapSpec;
  masks?: Mask[];
  grade?: Grade;
  label?: Label;
  src: string | null;
  credit: string;
  start: number;
  end: number;
  seg: number;
  media?: string;
  transition: 'none' | 'cut' | 'fade' | 'slide' | 'wipe';
  fit?: 'cover' | 'contain' | 'stack';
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
  px?: [number, number];
  box?: Box;
  cam?: [[number, number], [number, number]];
  track?: [number, number, number][];
  view?: [number, number, number, number];
  bg?: string;
  panels?: Panel[];
};

export type Stat = {value: string; label: string; direction: 'up' | 'down' | 'none'; at: number;
  top?: number};  // card top (px); set lower when faces fill the middle of the frame

export type Segment = {
  role: 'hook' | 'beat' | 'outro';
  start: number;
  end: number;
  onscreen: string;
  onscreenPlain?: string;
  /** words of the headline to underline (rough-notation), drawn in after the headline appears */
  highlight?: string;
  text: string;
  stat?: Stat;
};

export type Word = {text: string; start: number; end: number};
/** top: block top edge (px) and backing: soft dark backing behind the line - set by newsreels/captions.py for
 * clean captions. */
export type Caption = {start: number; end: number; seg: number; words: Word[]; top?: number; backing?: boolean};
export type Brand = {name: string; handle: string; accent: string; accent_text: string};
export type Music = {src: string; volume: number; duck: number; label?: string; ramp?: number; tail?: number};
export type Sfx = {at: number; src: string; volume: number};

export type VisualItem = {label: string; value?: string; sub?: string; muted?: boolean; at: number};
export type Visual = {type: 'list' | 'timeline' | 'price' | 'explain'; title: string; text?: string; items: VisualItem[];
  start: number; end: number; seg: number};

export type Timeline = {
  version?: number;
  style?: 'plain' | 'bold';
  /** clean: CleanCaption, placed by the program (default for new timelines); classic/absent: the style's own. */
  captionStyle?: 'clean' | 'classic';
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
  /** The shot the cover still shows (newsreels/gates.py cover_pick): its index, and seconds into it for clips. */
  cover?: {shot: number; at: number} | null;
};
