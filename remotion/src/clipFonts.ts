import {loadFont as loadFranklin} from '@remotion/google-fonts/LibreFranklin';
import {loadFont as loadNewsreader} from '@remotion/google-fonts/Newsreader';

// Clip reels: a newspaper serif for the headline, a Franklin-style sans for subtitles.
export const {fontFamily: SERIF} = loadNewsreader('normal', {weights: ['400', '500', '600'], subsets: ['latin']});
export const {fontFamily: SANS} = loadFranklin('normal', {weights: ['500', '600', '700'], subsets: ['latin']});
