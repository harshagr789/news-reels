import {registerRoot} from 'remotion';
import {ClipRoot} from './ClipRoot';

// Separate entry point for clip reels (python -m newsreels clip ...), so the news reel bundle is untouched.
registerRoot(ClipRoot);
