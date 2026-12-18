// ============================================================================
//  verify-win-ui.cjs —— Windows 版「浏览器代理开关」界面的真实渲染 + 交互验证
//
//  比 UOS 那版多做两件事：
//    · 真的【点按钮】：点「关闭代理」/「启动代理」，确认界面和注册表都真的变了
//      （演练模式下注册表落在 fakereg.json，所以可以放心真跑）
//    · 校验新增的「代理方式」卡片（PAC / 固定代理 两个单选 + 两个输入框 + 保存往返）
//
//  两个本机踩过的坑（照旧在调用方处理）：
//    · fullPage 截图会报错 → 改成"先把视口撑到整页尺寸，再普通截图"
//    · /tmp 只有 10MB tmpfs → 调用方必须把 TMPDIR 指到大盘
// ============================================================================
const { chromium } = require('playwright-core');

const BIN = process.env.CHS;
const BASE = 'http://127.0.0.1:' + process.env.PORT;
const OUT = process.env.OUT;
const REG = process.env.FAKEREG;   // 演练用的假注册表文件，用来核对"真写进去了"
const fs = require('fs');
const ARGS = ['--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
              '--no-proxy-server', '--proxy-bypass-list=*'];

let bad = 0;
const chk = (n, c, e) => {
  console.log('   ' + (c ? '\u2714' : '\u2716') + ' ' + n + (e ? '  ' + e : ''));
  if (!c) bad++;
};
const regHas = (mode) => {
  try {
    const d = JSON.parse(fs.readFileSync(REG, 'utf8'));
    return Object.keys(d).some(k => k.indexOf('Policies') >= 0 && d[k].ProxyMode === mode);
  } catch (e) { return false; }
};

async function shot(p, path) {
  const d = await p.evaluate(() => ({
    w: Math.ceil(document.documentElement.scrollWidth),
    h: Math.ceil(document.documentElement.scrollHeight),
  }));
  await p.setViewportSize({ width: Math.max(d.w, 320), height: Math.min(Math.max(d.h, 200), 4000) });
  await p.waitForTimeout(300);
  await p.screenshot({ path });
  return d;
}

// 本机 headless-shell 启动会间歇性失败，重试两轮基本都能起来
async function launchWithRetry(tries = 3) {
  let last;
  for (let i = 1; i <= tries; i++) {
    try {
      return await chromium.launch({ executablePath: BIN, args: ARGS });
    } catch (e) {
      last = e;
      console.log('   · 第 ' + i + ' 次启动浏览器失败：' + String(e.message).split('\n')[0].slice(0, 60));
      await new Promise(r => setTimeout(r, 1200));
    }
  }
  throw last;
}

(async () => {
  const errs = [], cerrs = [], failedreq = [];
  const browser = await launchWithRetry();
  const mk = async (w, h) => {
    const c = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 1, locale: 'zh-CN' });
    const p = await c.newPage();
    p.on('dialog', d => d.accept());                       // confirm() 一律确认
    p.on('pageerror', e => errs.push(String(e).slice(0, 160)));
    p.on('console', m => { if (m.type() === 'error') cerrs.push(m.text().slice(0, 160)); });
    p.on('requestfailed', r => failedreq.push(r.url() + ' :: ' + ((r.failure() || {}).errorText || '')));
    return p;
  };
  const ready = p => p.waitForFunction(() => {
    const e = document.getElementById('modeText');
    return e && e.textContent && e.textContent.indexOf('读取中') < 0;
  }, { timeout: 20000 });
  const modeText = p => p.evaluate(() => document.getElementById('modeText').textContent.trim());
  const waitAction = p => p.waitForFunction(() => {
    const t = document.getElementById('outTag');
    return t && t.textContent && t.textContent !== '' && document.getElementById('out').textContent.indexOf('正在执行') < 0;
  }, { timeout: 40000 });

  // ---------------- 第 1 屏：状态 ----------------
  const p = await mk(1180, 900);
  await p.goto(BASE + '/', { waitUntil: 'load', timeout: 30000 });
  await ready(p);
  const a = await p.evaluate(() => {
    const q = id => document.getElementById(id);
    return {
      h1: document.querySelector('h1').textContent.trim(),
      mode: q('modeText').textContent.trim(),
      hint: q('modeHint').textContent.trim(),
      pac: q('pacState').textContent.trim(),
      reg: q('regPath').textContent.trim(),
      perm: q('permState').textContent.trim(),
      buttons: Array.from(document.querySelectorAll('.btn b')).map(e => e.textContent.trim()),
      radios: Array.from(document.getElementsByName('pmode')).map(e => e.value),
      pacUrl: q('pacUrl').value,
      fixed: q('fixedProxy').value,
      hasDoh: !!q('dohOff'),
      hasScope: !!q('scopeMachine'),
      overflow: document.documentElement.scrollWidth - window.innerWidth,
      text: document.body.innerText,
    };
  });
  console.log('  —— 质检闸门 · 第 1 屏（状态 + 代理方式）——');
  chk('标题正确', a.h1.indexOf('浏览器代理开关') >= 0, '「' + a.h1 + '」');
  chk('状态已渲染（不是"读取中…"）', a.mode.length > 0 && a.mode.indexOf('读取中') < 0, '「' + a.mode + '」');
  chk('状态文案是已知模式',
      ['走 PAC 分流', '走固定代理', '纯直连', '策略未设置'].some(x => a.mode.indexOf(x) >= 0));
  chk('四个按钮齐全',
      ['启动代理', '关闭代理', '查看状态', '查看备份'].every(x => a.buttons.indexOf(x) >= 0),
      JSON.stringify(a.buttons));
  chk('代理方式两个单选都在',
      a.radios.length === 2 && a.radios.indexOf('pac_script') >= 0 && a.radios.indexOf('fixed_servers') >= 0,
      JSON.stringify(a.radios));
  chk('PAC 地址框有值', /^https?:\/\//.test(a.pacUrl), a.pacUrl);
  chk('固定代理框有值', a.fixed.indexOf('://') > 0, a.fixed);
  chk('DoH 开关存在', a.hasDoh);
  chk('作用域开关存在', a.hasScope);
  chk('注册表位置已显示', a.reg.indexOf('Policies') >= 0, a.reg);
  chk('操作权限已显示', a.perm.indexOf('管理员') >= 0, '「' + a.perm + '」');
  chk('无横向溢出', a.overflow <= 1, 'overflow=' + a.overflow);
  chk('正文足够长（不是空壳）', a.text.length > 400, a.text.length + ' 字');
  chk('不含失败/错误页文案', a.text.indexOf('读取失败') < 0);
  const d1 = await shot(p, OUT + '/win-界面-状态.png');
  console.log('     截图 ' + OUT + '/win-界面-状态.png  (' + d1.w + 'x' + d1.h + ')');

  // ---------------- 第 2 屏：备份展开 ----------------
  await p.click('#bBk');
  await p.waitForSelector('#bkCard:not(.hidden)', { timeout: 8000 });
  await p.waitForFunction(() => {
    const el = document.getElementById('bkBody');
    return el && (el.querySelector('table') || el.querySelector('.empty'));
  }, { timeout: 8000 });
  const bk = await p.evaluate(() => ({
    shown: !document.getElementById('bkCard').classList.contains('hidden'),
    rows: document.querySelectorAll('#bkBody tbody tr').length,
    count: document.getElementById('bkCount').textContent.trim(),
    hasOrig: !!document.querySelector('#bkBody .banner button'),
  }));
  console.log('  —— 质检闸门 · 第 2 屏（备份）——');
  chk('备份卡片已展开', bk.shown);
  chk('备份列表非空', bk.rows >= 1, bk.rows + ' 行，计数「' + bk.count + '」');
  chk('有「恢复原始」入口', bk.hasOrig === true);
  const d2 = await shot(p, OUT + '/win-界面-备份.png');
  console.log('     截图 ' + OUT + '/win-界面-备份.png  (' + d2.w + 'x' + d2.h + ')');

  // ---------------- 第 3 屏：窄屏 ----------------
  const p2 = await mk(430, 860);
  await p2.goto(BASE + '/', { waitUntil: 'load', timeout: 30000 });
  await ready(p2);
  const ov2 = await p2.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  console.log('  —— 质检闸门 · 第 3 屏（窄屏 430px）——');
  chk('窄屏无横向溢出', ov2 <= 1, 'overflow=' + ov2);
  const d3 = await shot(p2, OUT + '/win-界面-窄屏.png');
  console.log('     截图 ' + OUT + '/win-界面-窄屏.png  (' + d3.w + 'x' + d3.h + ')');

  // ---------------- 交互：真点按钮 ----------------
  console.log('  —— 质检闸门 · 交互（真点按钮，核对注册表）——');
  await p.click('#bOff');
  await waitAction(p);
  const off = await p.evaluate(() => ({
    tag: document.getElementById('outTag').textContent.trim(),
    out: document.getElementById('out').textContent,
  }));
  await p.waitForTimeout(600);
  chk('点「关闭代理」返回成功', off.tag === '成功', '标记「' + off.tag + '」');
  chk('结果文本交代了直连', off.out.indexOf('直连') >= 0);
  chk('注册表里真的写成了 direct', regHas('direct'));
  chk('状态卡同步变成纯直连', (await modeText(p)).indexOf('纯直连') >= 0, '「' + await modeText(p) + '」');

  await p.click('#bOn');
  await waitAction(p);
  const on = await p.evaluate(() => ({
    tag: document.getElementById('outTag').textContent.trim(),
    out: document.getElementById('out').textContent,
  }));
  await p.waitForTimeout(600);
  chk('点「启动代理」返回成功', on.tag === '成功', '标记「' + on.tag + '」');
  chk('注册表里真的写回了 pac_script', regHas('pac_script'));
  chk('状态卡同步变回走 PAC 分流', (await modeText(p)).indexOf('PAC 分流') >= 0, '「' + await modeText(p) + '」');

  // 设置往返：改 PAC 地址 → 保存 → 刷新后还在
  const NEWURL = 'http://127.0.0.1:8089/proxy.pac?win=1';
  await p.fill('#pacUrl', NEWURL);
  await p.click('#bSave');
  await p.waitForFunction(() => document.getElementById('cfgMsg').textContent.indexOf('已保存') >= 0,
                          { timeout: 15000 });
  await p.reload({ waitUntil: 'load' });
  await ready(p);
  const kept = await p.evaluate(() => document.getElementById('pacUrl').value);
  chk('设置保存后刷新仍在', kept === NEWURL, kept);

  // ---------------- 运行期错误 ----------------
  console.log('  —— 运行期错误 ——');
  chk('无 JS 运行期异常', errs.length === 0, errs.slice(0, 3).join(' | '));
  chk('无控制台 error', cerrs.length === 0, cerrs.slice(0, 3).join(' | '));
  chk('无失败请求', failedreq.length === 0, failedreq.slice(0, 3).join(' | '));

  await browser.close();
  console.log(bad === 0 ? '\n  \u2705 全部通过' : '\n  \u26d4 有 ' + bad + ' 项未通过');
  process.exit(bad === 0 ? 0 : 1);
})().catch(e => {
  console.log('  \u26d4 套件异常: ' + e.message);
  process.exit(2);
});
