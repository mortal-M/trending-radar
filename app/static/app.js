let since = 'daily';
let controller;
let version = 0;
const list = document.querySelector('#list');
const statusLine = document.querySelector('#status');
const warning = document.querySelector('#warning');
const refresh = document.querySelector('#refresh');
const labels = {daily:'今日',weekly:'本周',monthly:'本月'};
function element(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}
function showEmpty(title, text) {
  const box = element('div','empty');
  box.append(element('strong','',title),element('div','',text));
  list.replaceChildren(box);
}
async function load(quiet = false) {
  const request = ++version;
  controller?.abort();
  controller = new AbortController();
  const selected = since;
  refresh.disabled = true;
  list.setAttribute('aria-busy','true');
  warning.hidden = true;
  if (!quiet) { showEmpty('正在同步榜单', '首次获取可能需要一些时间…'); statusLine.textContent = '正在连接 GitHub…'; }
  try {
    const language = document.querySelector('#language').value.toLowerCase();
    const response = await fetch(`/api/trending?${new URLSearchParams({since:selected,language})}`, {signal:controller.signal});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || '请求失败，请稍后重试。');
    if (request !== version) return;
    const rows = data.items.map((repo, i) => {
      const row = element('article','repo');
      const body = element('div','repo-body');
      const link = element('a','repo-title',repo.name);
      const url = new URL(repo.url);
      if (url.protocol !== 'https:' || url.hostname !== 'github.com') throw new Error('项目链接无效');
      link.href = url.href; link.target = '_blank'; link.rel = 'noopener noreferrer';
      const meta = element('div','meta');
      if (repo.language) meta.append(element('span','',`● ${repo.language}`));
      meta.append(element('span','',`☆ ${repo.stars}`),element('span','',`⑂ ${repo.forks}`));
      if (repo.gain) meta.append(element('span','gain',repo.gain.replace(/stars? (today|this week|this month)/,`颗星 · ${labels[selected]}新增`)));
      body.append(link,element('p','',repo.description || '这个项目尚未填写简介。'),meta);
      row.append(element('span','rank',String(i+1).padStart(2,'0')),body);
      return row;
    });
    list.replaceChildren(...rows);
    const origin = data.delivery === 'cloud' ? '云端采集' : '本机直连';
    statusLine.textContent = `${labels[selected]}趋势 · ${rows.length} 个项目 · 数据采集于 ${new Date(data.synced_at).toLocaleString('zh-CN')} · ${origin}${data.refreshing ? ' · 后台更新中' : data.stale ? ' · 降级数据' : ''}`;
    if (data.warning) {warning.textContent=data.warning;warning.hidden=false;}
  } catch (error) {
    if (request !== version || error.name === 'AbortError') return;
    if (!quiet) showEmpty('暂时无法同步',error.message);
    statusLine.textContent = quiet ? '自动更新失败，保留当前显示内容' : '同步失败 · 可稍后重试';
    warning.textContent = error.message; warning.hidden=false;
  } finally {
    if (request === version) {refresh.disabled=false;list.setAttribute('aria-busy','false');}
  }
}
document.querySelectorAll('[data-since]').forEach(button => button.addEventListener('click',()=>{
  since=button.dataset.since;
  document.querySelectorAll('[data-since]').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
  load();
}));
document.querySelector('#language').addEventListener('change',()=>load());
refresh.addEventListener('click',()=>load());
setInterval(()=>{if(!document.hidden && !refresh.disabled) load(true);},60000);
load();
fetch('/api/status').then(r=>r.json()).then(data=>{
  document.querySelector('#mode').textContent = data.cloud_configured
    ? '云端快照优先 · 本机直连备用 · 本地缓存保底'
    : '本机直连模式 · 云端仓库待配置 · 本地缓存保底';
}).catch(()=>{});
