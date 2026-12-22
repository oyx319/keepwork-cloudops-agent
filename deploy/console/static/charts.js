import { colors, series, clouds } from "./data.js";
function line(points) {
  return points
    .map(([x, y], i) => {
      if (!i) return `M${x} ${y}`;
      const [a, b] = points[i - 1],
        d = (x - a) * 0.38;
      return `C${a + d} ${b} ${x - d} ${y} ${x} ${y}`;
    })
    .join("");
}
function area(id, path, c, x, w, h) {
  return `<defs><linearGradient id="${id}" x2="0" y2="1"><stop stop-color="${c}" stop-opacity=".22"/><stop offset="1" stop-color="${c}" stop-opacity="0"/></linearGradient></defs>
<path fill="url(#${id})" d="${path} L${w} ${h} H${x}Z"/><path fill="none" stroke="${c}" stroke-width="2.6" stroke-linecap="round" d="${path}"/>`;
}
export function spark(i) {
  const s = series[i],
    m = Math.min(...s);
  return `<svg class="spark" viewBox="0 0 104 48" preserveAspectRatio="none">${area("s" + i, line(s.map((y, j) => [2 + j * 6.6, 39 - ((y - m) * 34) / (Math.max(...s) - m)])), colors[i], 2, 101, 48)}</svg>`;
}
export function ring(account) {
  let offset = 0;
  const list = clouds
    .map((c, i) => ({ ...c, i }))
    .filter((c) => account < 0 || account === c.i);
  const sum = list.reduce((n, c) => n + c.count, 0);
  return `<div class="ringbody"><div class="ring"><svg viewBox="0 0 200 200">${list
    .map((c) => {
      const len = (c.count * 100) / sum;
      const mark = `<circle cx="100" cy="100" r="84" fill="none" stroke="${c.color}" stroke-width="27" pathLength="100" stroke-dasharray="${len - (len === 100 ? 0 : 0.64)} 100" stroke-dashoffset="-${offset}" data-act="account" data-id="${c.i}" style="cursor:pointer"><title>${c.label} · ${c.count} 个资源</title></circle>`;
      offset += len;
      return mark;
    })
    .join(
      "",
    )}</svg><div class="center" style="pointer-events:none"><strong>${sum}</strong><small>资源总数</small></div></div>
<div class="ringlegend">${list.map((c) => `<button data-act="account" data-id="${c.i}"><i class="dot" style="color:${c.color}"></i>${c.label}<b>${c.count}</b></button>`).join("")}${account < 0 ? "" : '<button class="link" data-act="account" data-id="-1">全部账号</button>'}</div></div>`;
}
export function plot(el, days, account) {
  if (!el) return;
  const w = el.clientWidth,
    h = el.clientHeight,
    l = 47,
    r = w - 18,
    b = h - 30;
  const scale = account < 0 ? 1 : [0.44, 0.3, 0.16, 0.1][account];
  const seq = [
    740, 860, 780, 940, 1180, 960, 1060, 910, 800, 920, 1160, 980, 1070, 1230,
    920, 1060, 840, 820, 1040, 1090, 890, 940, 1030, 790, 1140, 950, 1320, 1040,
    1280, 1450,
  ];
  const xs = seq.slice(-days).map((_, i) => l + ((r - l) * i) / (days - 1));
  const vals = seq
    .slice(-days)
    .map((v, i) => [
      Math.round(v * scale),
      Math.round((690 + Math.sin(i * 1.72) * 115 + (i * 200) / days) * scale),
    ]);
  const step = Math.ceil((380 * scale) / 50) * 50,
    y = (v) => b - ((b - 14) * v) / (4 * step);
  const labels = xs.map((_, i) => {
    const d = new Date();
    d.setDate(d.getDate() - days + i + 1);
    return d.getMonth() + 1 + "/" + d.getDate();
  });
  const points = (k) => xs.map((x, i) => [x, y(vals[i][k])]);
  const n = Math.min(days, Math.max(3, Math.floor((r - l) / 52))),
    ticks = Array.from({ length: n }, (_, i) =>
      Math.round(((days - 1) * i) / (n - 1)),
    );
  el.innerHTML = `<svg viewBox="0 0 ${w} ${h}">${[0, 1, 2, 3, 4].map((i) => `<text x="${l - 11}" y="${y(step * i) + 4}" text-anchor="end">${(step * i).toLocaleString()}</text><path d="M${l} ${y(step * i)}H${r}" stroke="#e3e9f2" stroke-dasharray="4 4"/>`).join("")}
${ticks.map((i) => `<text x="${xs[i]}" y="${h - 6}" text-anchor="middle">${labels[i]}</text>`).join("")}
${area("mainFill", line(points(0)), colors[0], l, r, b)}
<path d="${line(points(1))}" fill="none" stroke="#a287ff" stroke-width="2.2" stroke-dasharray="6 5"/><g></g></svg><div class="tip" hidden></div>`;
  const tip = el.lastElementChild,
    g = el.querySelector("g");
  el.onpointermove = (e) => {
    const i = Math.max(
        0,
        Math.min(
          days - 1,
          Math.round(
            ((e.clientX - el.getBoundingClientRect().left - l) / (r - l)) *
              (days - 1),
          ),
        ),
      ),
      x = xs[i];
    g.innerHTML = `<path d="M${x} 10V${b}" stroke="#a8b8d4" stroke-dasharray="3 3"/>${vals[i].map((v, j) => `<circle cx="${x}" cy="${y(v)}" r="5" stroke="white" stroke-width="2" fill="${colors[j]}"/>`).join("")}`;
    tip.hidden = false;
    tip.style.top = "15px";
    tip.style.left = (x > w - 150 ? x - 143 : x + 10) + "px";
    tip.innerHTML = `${labels[i]}<br>本期　¥${vals[i][0]}<br>上期　¥${vals[i][1]}`;
  };
  el.onpointerleave = () => {
    g.innerHTML = "";
    tip.hidden = true;
  };
}
