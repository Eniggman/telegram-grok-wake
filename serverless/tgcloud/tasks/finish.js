// tasks/finish.js — runs after the grouping window of an album or a comment+forwards burst
// (v5.1; replaces the busy-wait pause, the runtime has no timers). Input: see lib/bridge.js.
import { finishAlbum, finishBurst } from '../lib/bridge.js';

export default async function (input, ctx) {
  return input.kind === 'album' ? finishAlbum(input, ctx) : finishBurst(input, ctx);
}
