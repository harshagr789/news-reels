import {loadFont as loadAnton} from '@remotion/google-fonts/Anton';
import {loadFont as loadInter} from '@remotion/google-fonts/Inter';

export const {fontFamily: HEAD} = loadAnton('normal', {weights: ['400'], subsets: ['latin']});
export const {fontFamily: BODY} = loadInter('normal', {weights: ['500', '600', '700', '800'], subsets: ['latin']});
