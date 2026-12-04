// The unread count drawn on the tray icon (Windows, Linux) and as the
// taskbar overlay (Windows): a red pill with white digits in the corner.
// Electron can't put text on a tray icon there (macOS shows it as the
// menu bar title), so it is drawn into the icon's pixels. Pure functions on
// raw BGRA bitmaps (nativeImage.toBitmap / createFromBitmap), testable
// without Electron.
"use strict";

// 3×5 pixel font: one string of 15 bits per character, row by row.
const GLYPHS = {
  0: "111101101101111", 1: "010110010010111", 2: "111001111100111", 3: "111001111001111",
  4: "101101111001001", 5: "111100111001111", 6: "111100111101111", 7: "111001001001001",
  8: "111101111101111", 9: "111101111001111", "+": "000010111010000",
};

const RED = [0x3b, 0x30, 0xe5]; // (B, G, R)
const WHITE = [0xff, 0xff, 0xff];

/** "" for none, "1"…"9", then "9+". */
function badgeLabel(count) {
  const n = Math.floor(Number(count) || 0);
  if (n <= 0) return "";
  return n > 9 ? "9+" : String(n);
}

/** The count in a page title such as "(3) Airgap" or "(99+) Airgap". */
function countFromTitle(title) {
  const m = /^\((\d+)(\+?)\)/.exec(title || "");
  if (!m) return 0;
  return Number(m[1]) + (m[2] ? 1 : 0);
}

// Source-over blend of an opaque colour with coverage a (0…1) onto a
// premultiplied BGRA pixel.
function blend(buf, i, color, a) {
  if (a <= 0) return;
  const k = 1 - a;
  buf[i] = Math.round(color[0] * a + buf[i] * k);
  buf[i + 1] = Math.round(color[1] * a + buf[i + 1] * k);
  buf[i + 2] = Math.round(color[2] * a + buf[i + 2] * k);
  buf[i + 3] = Math.round(255 * a + buf[i + 3] * k);
}

/**
 * Draw the badge into a size×size BGRA bitmap (in place).
 * full: the badge fills the image (the Windows taskbar overlay); otherwise
 * it sits in the bottom-right corner of the icon.
 */
function drawBadge(buf, size, label, { full = false } = {}) {
  if (!label) return buf;
  if (buf.length < size * size * 4) throw new Error("bitmap too small");
  const scale = Math.max(1, Math.floor(size / 16) * (full ? 2 : 1));
  const glyphW = 3 * scale;
  const gap = scale;
  const textW = label.length * glyphW + (label.length - 1) * gap;
  const textH = 5 * scale;
  const padY = Math.max(2, Math.round(scale * 1.5));
  const h = full ? size : textH + padY * 2;
  const w = full ? size : Math.min(size, Math.max(h, textW + padY * 2));
  const x0 = size - w;
  const y0 = size - h;
  const r = h / 2;
  // The pill, anti-aliased (4×4 samples per pixel).
  for (let y = y0; y < size; y++) {
    for (let x = x0; x < size; x++) {
      let hits = 0;
      for (let sy = 0; sy < 4; sy++) {
        for (let sx = 0; sx < 4; sx++) {
          const px = x + (sx + 0.5) / 4 - x0;
          const py = y + (sy + 0.5) / 4 - y0;
          const cx = Math.min(Math.max(px, r), w - r);
          const dx = px - cx;
          const dy = py - r;
          if (dx * dx + dy * dy <= r * r) hits++;
        }
      }
      blend(buf, (y * size + x) * 4, RED, hits / 16);
    }
  }
  // The digits, centred in the pill.
  const tx = x0 + Math.round((w - textW) / 2);
  const ty = y0 + Math.round((h - textH) / 2);
  [...label].forEach((ch, n) => {
    const bits = GLYPHS[ch];
    if (!bits) return;
    for (let row = 0; row < 5; row++) {
      for (let col = 0; col < 3; col++) {
        if (bits[row * 3 + col] !== "1") continue;
        for (let yy = 0; yy < scale; yy++) {
          for (let xx = 0; xx < scale; xx++) {
            const x = tx + n * (glyphW + gap) + col * scale + xx;
            const y = ty + row * scale + yy;
            if (x >= 0 && y >= 0 && x < size && y < size) blend(buf, (y * size + x) * 4, WHITE, 1);
          }
        }
      }
    }
  });
  return buf;
}

module.exports = { badgeLabel, countFromTitle, drawBadge };
