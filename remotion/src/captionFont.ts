import {cancelRender, continueRender, delayRender} from 'remotion';
import franklin from './fonts/LibreFranklin-VariableFont_wght.ttf';

// Clean captions: Libre Franklin from a file bundled with the template (no Google Fonts fetch at render time,
// which fails when the network drops). newsreels/captions.py measures line breaks with the same file.
export const CAPTION = 'NewsBuddy Libre Franklin';

const waitForFont = delayRender('Loading the caption font');
const face = new FontFace(CAPTION, `url('${franklin}') format('truetype')`, {weight: '100 900'});
face.load()
  .then(() => {
    document.fonts.add(face);
    continueRender(waitForFont);
  })
  .catch((err) => cancelRender(err));
