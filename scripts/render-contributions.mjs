// node scripts/render-contributions.mjs < calendar.json
// Input: sorted [{date: 'YYYY-MM-DD', count: integer}] from the owner's calendar.
// Only the two rendered cards belong in the public repository, not the source data.
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import assert from 'node:assert/strict';

const days = JSON.parse(readFileSync(0, 'utf8'));
assert(Array.isArray(days) && days.length >= 365 && days.length <= 371);
const start = Date.parse(days[0].date);
assert.equal(new Date(start).getUTCDay(), 0);
let total = 0, streak = 0, longest = 0, active = 0;
let best = days[0];
for (const [i, day] of days.entries()) {
  assert.equal(day.date, new Date(start + i * 86400000).toISOString().slice(0, 10));
  assert(Number.isSafeInteger(day.count) && day.count >= 0 && day.count < 1000000);
  total += day.count;
  if (day.count > best.count) best = day;
  if (day.count) active++;
  streak = day.count ? streak + 1 : 0;
  longest = Math.max(streak, longest);
}
assert(total > 0, 'Empty calendar: keep the last good cards');
const format = (day, year = true) => new Date(day.date).toLocaleDateString('en-US', {
  timeZone: 'UTC', month: 'short', day: 'numeric', year: year ? 'numeric' : undefined,
});
const num = n => n.toLocaleString('en-US');
const themes = {
  dark: ['#131822', '#f4f7fb', '#a8b3c5', '#2a323e', ['#222e36','#215333','#2d8240','#39ac52','#5bd969','#92ef88']],
  light: ['#ffffff', '#1f2328', '#59636e', '#dce2e8', ['#e8ecf1','#a4e9b2','#65d783','#36b95e','#209447','#117339']],
};
const shade = (hex, k) => '#' + hex.slice(1).match(/../g).map(c => Math.round(parseInt(c,16)*k).toString(16).padStart(2,'0')).join('');
function render([bg, fg, muted, line, colors]) {
  const title = `${num(total)} GitHub contributions by @ardjo-s, ${format(days[0])} to ${format(days.at(-1))}`;
  const parts = [`<svg xmlns="http://www.w3.org/2000/svg" width="680" height="456" viewBox="0 0 680 456" role="img" aria-label="${title}">`,
    `<title>${title}</title>`, `<rect x=".5" y=".5" width="679" height="455" rx="12" fill="${bg}" stroke="${line}"/>`,
    '<g font-family="-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif">'];
  function text(x,y,str,size=11,color=muted,weight=400,anchor='start') {
    parts.push(`<text x="${x}" y="${y}" font-size="${size}" fill="${color}" font-weight="${weight}" text-anchor="${anchor}">${str}</text>`);
  }
  text(24,31,'GitHub contributions',16,fg,600);
  text(656,30,`${format(days[0])} – ${format(days.at(-1))}`,11,muted,400,'end');
  // Weeks run down-right; weekdays run down-left. Paint back to front.
  // Square-root heights preserve quiet days alongside unusually high peaks.
  const height = Math.min(101, ...days.map(({count}, i) => {
    const y = 88 + 5*(Math.floor(i/7) + i%7);
    return count ? (y - 57) / Math.sqrt(count / best.count) : Infinity;
  }));
  for (const [i, {count}] of days.entries()) {
    const w = Math.floor(i/7), d = i%7;
    const x = 110 + 10*(w-d), y = 88 + 5*(w+d);
    const ratio = Math.sqrt(count / best.count);
    const h = 4 + Math.round(height*ratio);
    const c = colors[Math.ceil(5*ratio)];
    parts.push(`<g transform="translate(${x} ${y-h})"><path fill="${shade(c,.76)}" d="M-10 0l10 5v${h}l-10 -5Z"/><path fill="${shade(c,.59)}" d="M0 5l10 -5v${h}l-10 5Z"/><path fill="${c}" d="M0 -5l10 5 -10 5 -10 -5Z"/></g>`);
  }
  parts.push(`<path stroke="${line}" d="M24 393h632"/>`);
  for (const [x,label,value] of [[24,'Contributions',num(total)],[198,'Active days',active],[356,`Best day · ${format(best,false)}`,num(best.count)],[514,'Longest streak',`${longest} days`]]) {
    text(x,415,label,11,muted,500);
    text(x,438,value,17,x===24?colors[5]:fg,600);
  }
  return parts.join('\n') + '\n</g></svg>\n';
}
mkdirSync('assets/contributions', {recursive:true});
for (const [mode, theme] of Object.entries(themes)) {
  writeFileSync(`assets/contributions/${mode}.svg`,render(theme));
}
console.log({total,active,longest,best,end:days.at(-1).date});
