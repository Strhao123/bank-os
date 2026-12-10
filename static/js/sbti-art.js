/* ============================================================
   SBTI 人格插画
   27 种人格的官方角色图（源自 SBTI 原版测试，版权归原作者
   B站 @蛆肉儿串儿 所有，仅本地缓存展示）。

   文件由 tools/fetch_sbti_art.py 抓取并裁切：
     static/sbti/face/<code>.png   角色方图
     static/sbti/card/<code>.webp  官方结果卡
   ============================================================ */

const SBTI_FACE_BASE = '/static/sbti/face/';
const SBTI_CARD_BASE = '/static/sbti/card/';

/* 与后端 SBTI_TYPES 的 code 一一对应；WOC! 的文件名去掉了感叹号 */
const SBTI_ART_FILE = {
  'CTRL': 'CTRL', 'ATM-er': 'ATM-er', 'Dior-s': 'Dior-s', 'BOSS': 'BOSS',
  'THAN-K': 'THAN-K', 'OH-NO': 'OH-NO', 'GOGO': 'GOGO', 'SEXY': 'SEXY',
  'LOVE-R': 'LOVE-R', 'MUM': 'MUM', 'FAKE': 'FAKE', 'OJBK': 'OJBK',
  'MALO': 'MALO', 'JOKE-R': 'JOKE-R', 'WOC!': 'WOC', 'THIN-K': 'THIN-K',
  'SHIT': 'SHIT', 'ZZZZ': 'ZZZZ', 'POOR': 'POOR', 'MONK': 'MONK',
  'IMSB': 'IMSB', 'SOLO': 'SOLO', 'FUCK': 'FUCK', 'DEAD': 'DEAD',
  'IMFW': 'IMFW', 'HHHH': 'HHHH', 'DRUNK': 'DRUNK',
};

function sbtiFaceUrl(code) {
  const file = SBTI_ART_FILE[code];
  return file ? SBTI_FACE_BASE + file + '.png' : '';
}

function sbtiCardUrl(code) {
  const file = SBTI_ART_FILE[code];
  return file ? SBTI_CARD_BASE + file + '.webp' : '';
}

/* 面板 / 图鉴用的小图；lazy 只在图鉴里开启，避免一次拉 27 张 */
function sbtiImg(code, size, opts) {
  const src = sbtiFaceUrl(code);
  if (!src) return '';
  const o = opts || {};
  const loading = o.lazy ? ' loading="lazy" decoding="async"' : ' decoding="async"';
  return `<img class="sbti-art" src="${src}" width="${size}" height="${size}"
    alt="${sbtiLabel(code)}"${loading}>`;
}

/* 空状态：账本数据还不够推演时用虚线占位，明确表示「还没有结论」 */
function sbtiEmptySvg(size) {
  const s = size || 96;
  const ink = '#2B2622';
  return `<svg class="sbti-art" viewBox="0 0 96 96" width="${s}" height="${s}"
    role="img" aria-label="账本数据还不足以下结论" focusable="false">
    <circle cx="48" cy="50" r="26" fill="#F2EFEA" stroke="${ink}" stroke-width="2" stroke-dasharray="6 6"/>
    <circle cx="38" cy="47" r="2.4" fill="${ink}" opacity=".35"/>
    <circle cx="58" cy="47" r="2.4" fill="${ink}" opacity=".35"/>
    <path d="M42 58h12" fill="none" stroke="${ink}" stroke-width="2.2" stroke-linecap="round" opacity=".35"/>
  </svg>`;
}

function sbtiLabel(code) {
  return ({
    CTRL: '拿捏者', 'ATM-er': '送钱者', 'Dior-s': '屌丝', BOSS: '领导者',
    'THAN-K': '感恩者', 'OH-NO': '哦不人', GOGO: '行者', SEXY: '尤物',
    'LOVE-R': '多情者', MUM: '妈妈', FAKE: '伪人', OJBK: '无所谓人',
    MALO: '吗喽', 'JOKE-R': '小丑', 'WOC!': '握草人', 'THIN-K': '思考者',
    SHIT: '愤世者', ZZZZ: '装死者', POOR: '贫困者', MONK: '僧人',
    IMSB: '傻者', SOLO: '孤儿', FUCK: '草者', DEAD: '死者',
    IMFW: '废物', HHHH: '傻乐者', DRUNK: '酒鬼',
  })[code] || 'SBTI 人格';
}