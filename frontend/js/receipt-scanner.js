/**
 * SD-GEN016 Smart Receipt Scanner (Client-side Canvas Engine)
 * 100% offline, works across Web, PWA, iOS Safari, and Android Capacitor APK.
 *
 * Features:
 * - EXIF-aware decoding (createImageBitmap with Image fallback)
 * - Automatic receipt bounding-box detection (paper brightness + low-saturation Otsu + largest component)
 * - Illumination / shadow flattening (local background normalization)
 * - High-contrast document tone curve (preserves fiscal QR codes and fine thermal print)
 * - Mild 3x3 unsharp mask for razor-sharp digits & QR modules
 * - 90-degree rotation & manual crop margin overrides (top/bottom/left/right %)
 * - Compact WebP / JPEG output (~120-250 KB)
 */

(function () {
  const MAX_WORK_SIDE = 1600;
  const DETECT_MAX_SIDE = 240;

  async function loadDrawableImage(file) {
    if (typeof createImageBitmap === 'function') {
      try {
        const bmp = await createImageBitmap(file, { imageOrientation: 'from-image' });
        return {
          source: bmp,
          width: bmp.width,
          height: bmp.height,
          cleanup: () => { try { bmp.close(); } catch (_) {} },
        };
      } catch (_) {
        // Fallback below
      }
    }
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        URL.revokeObjectURL(url);
        resolve({
          source: img,
          width: img.naturalWidth || img.width,
          height: img.naturalHeight || img.height,
          cleanup: () => {},
        });
      };
      img.onerror = (err) => {
        URL.revokeObjectURL(url);
        reject(err || new Error('Не вдалося декодувати зображення'));
      };
      img.src = url;
    });
  }

  function renderRotatedCanvas(drawable, rotateDeg = 0) {
    const deg = ((rotateDeg % 360) + 360) % 360;
    const swap = deg === 90 || deg === 270;
    const srcW = drawable.width;
    const srcH = drawable.height;
    const scale = Math.min(1, MAX_WORK_SIDE / Math.max(srcW, srcH));
    const drawW = Math.max(1, Math.round(srcW * scale));
    const drawH = Math.max(1, Math.round(srcH * scale));

    const canvas = document.createElement('canvas');
    canvas.width = swap ? drawH : drawW;
    canvas.height = swap ? drawW : drawH;
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    ctx.save();
    ctx.translate(canvas.width / 2, canvas.height / 2);
    if (deg !== 0) ctx.rotate((deg * Math.PI) / 180);
    ctx.drawImage(drawable.source, -drawW / 2, -drawH / 2, drawW, drawH);
    ctx.restore();
    return canvas;
  }

  function computeOtsuThreshold(scores) {
    const hist = new Uint32Array(256);
    const total = scores.length;
    for (let i = 0; i < total; i++) {
      hist[scores[i]]++;
    }
    let sumAll = 0;
    for (let t = 0; t < 256; t++) sumAll += t * hist[t];

    let sumB = 0;
    let wB = 0;
    let maxVar = -1;
    let bestT = 128;

    for (let t = 0; t < 256; t++) {
      wB += hist[t];
      if (wB === 0) continue;
      const wF = total - wB;
      if (wF === 0) break;
      sumB += t * hist[t];
      const mB = sumB / wB;
      const mF = (sumAll - sumB) / wF;
      const diff = mB - mF;
      const between = wB * wF * diff * diff;
      if (between > maxVar) {
        maxVar = between;
        bestT = t;
      }
    }
    return bestT;
  }

  /**
   * Detects the receipt paper bounding box in normalized [0..1] coordinates:
   * { left, top, right, bottom, detected }
   */
  function detectReceiptBounds(srcCanvas) {
    const scale = Math.min(1, DETECT_MAX_SIDE / Math.max(srcCanvas.width, srcCanvas.height));
    const w = Math.max(16, Math.round(srcCanvas.width * scale));
    const h = Math.max(16, Math.round(srcCanvas.height * scale));

    const tmp = document.createElement('canvas');
    tmp.width = w;
    tmp.height = h;
    const ctx = tmp.getContext('2d', { willReadFrequently: true });
    ctx.drawImage(srcCanvas, 0, 0, w, h);
    const data = ctx.getImageData(0, 0, w, h).data;

    const total = w * h;
    const scores = new Uint8Array(total);
    for (let i = 0; i < total; i++) {
      const p = i * 4;
      const r = data[p];
      const g = data[p + 1];
      const b = data[p + 2];
      const lum = 0.299 * r + 0.587 * g + 0.114 * b;
      const maxC = r > g ? (r > b ? r : b) : (g > b ? g : b);
      const minC = r < g ? (r < b ? r : b) : (g < b ? g : b);
      const sat = maxC - minC;
      // Thermal paper is bright and neutral (low saturation)
      const val = Math.max(0, Math.min(255, Math.round(lum - 0.65 * sat)));
      scores[i] = val;
    }

    const threshold = Math.max(70, Math.min(220, computeOtsuThreshold(scores) - 6));
    const mask = new Uint8Array(total);
    let fgCount = 0;
    for (let i = 0; i < total; i++) {
      if (scores[i] >= threshold) {
        mask[i] = 1;
        fgCount++;
      }
    }

    // If almost everything or almost nothing is foreground, keep full frame
    const fgRatio = fgCount / total;
    if (fgRatio < 0.08 || fgRatio > 0.93) {
      return { left: 0, top: 0, right: 1, bottom: 1, detected: false };
    }

    // Largest connected component (4-neighbor BFS)
    const visited = new Uint8Array(total);
    const queue = new Int32Array(total);
    let bestArea = 0;
    let bestBox = null;

    for (let idx = 0; idx < total; idx++) {
      if (!mask[idx] || visited[idx]) continue;
      let head = 0;
      let tail = 0;
      queue[tail++] = idx;
      visited[idx] = 1;

      let minX = w;
      let maxX = 0;
      let minY = h;
      let maxY = 0;
      let area = 0;

      while (head < tail) {
        const cur = queue[head++];
        const cx = cur % w;
        const cy = (cur - cx) / w;
        area++;
        if (cx < minX) minX = cx;
        if (cx > maxX) maxX = cx;
        if (cy < minY) minY = cy;
        if (cy > maxY) maxY = cy;

        if (cx > 0) {
          const n = cur - 1;
          if (mask[n] && !visited[n]) { visited[n] = 1; queue[tail++] = n; }
        }
        if (cx + 1 < w) {
          const n = cur + 1;
          if (mask[n] && !visited[n]) { visited[n] = 1; queue[tail++] = n; }
        }
        if (cy > 0) {
          const n = cur - w;
          if (mask[n] && !visited[n]) { visited[n] = 1; queue[tail++] = n; }
        }
        if (cy + 1 < h) {
          const n = cur + w;
          if (mask[n] && !visited[n]) { visited[n] = 1; queue[tail++] = n; }
        }
      }

      if (area > bestArea) {
        bestArea = area;
        bestBox = { minX, maxX, minY, maxY };
      }
    }

    if (!bestBox) {
      return { left: 0, top: 0, right: 1, bottom: 1, detected: false };
    }

    const boxW = (bestBox.maxX - bestBox.minX + 1) / w;
    const boxH = (bestBox.maxY - bestBox.minY + 1) / h;
    const boxAreaRatio = boxW * boxH;

    // Guard against tiny highlights or full-image false crops
    if (boxAreaRatio < 0.12 || boxAreaRatio > 0.94 || boxW < 0.18 || boxH < 0.18) {
      return { left: 0, top: 0, right: 1, bottom: 1, detected: false };
    }

    // Add gentle safe margin around detected receipt edges so no text/QR is ever clipped
    const padX = Math.max(0.025, boxW * 0.045);
    const padY = Math.max(0.02, boxH * 0.03);
    const left = Math.max(0, bestBox.minX / w - padX);
    const right = Math.min(1, (bestBox.maxX + 1) / w + padX);
    const top = Math.max(0, bestBox.minY / h - padY);
    const bottom = Math.min(1, (bestBox.maxY + 1) / h + padY);

    return { left, top, right, bottom, detected: true };
  }

  /**
   * Flattens uneven lighting/shadows, boosts text/QR contrast, and applies mild sharpening.
   */
  function enhanceReceiptCanvas(canvas) {
    const w = canvas.width;
    const h = canvas.height;
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    const imgData = ctx.getImageData(0, 0, w, h);
    const data = imgData.data;

    // 1. Estimate smooth local background brightness via downscaled blurred canvas
    const bgW = Math.max(16, Math.min(64, Math.round(w / 18)));
    const bgH = Math.max(16, Math.min(64, Math.round(h / 18)));
    const bgSmall = document.createElement('canvas');
    bgSmall.width = bgW;
    bgSmall.height = bgH;
    const bgSmallCtx = bgSmall.getContext('2d', { willReadFrequently: true });
    bgSmallCtx.drawImage(canvas, 0, 0, bgW, bgH);

    // 2-pass morphological light-background smoothing (takes high-percentile brightness)
    const smallData = bgSmallCtx.getImageData(0, 0, bgW, bgH);
    const sd = smallData.data;
    const graySmall = new Float32Array(bgW * bgH);
    for (let i = 0; i < bgW * bgH; i++) {
      const p = i * 4;
      graySmall[i] = 0.299 * sd[p] + 0.587 * sd[p + 1] + 0.114 * sd[p + 2];
    }

    // Dilate (local max in 5x5) then box blur so dark text/QR never darkens the estimated paper background
    const dilated = new Float32Array(bgW * bgH);
    for (let y = 0; y < bgH; y++) {
      for (let x = 0; x < bgW; x++) {
        let mx = 0;
        for (let dy = -2; dy <= 2; dy++) {
          const yy = Math.max(0, Math.min(bgH - 1, y + dy));
          for (let dx = -2; dx <= 2; dx++) {
            const xx = Math.max(0, Math.min(bgW - 1, x + dx));
            const v = graySmall[yy * bgW + xx];
            if (v > mx) mx = v;
          }
        }
        dilated[y * bgW + x] = mx;
      }
    }

    // Smooth the dilated background map
    const smoothBg = new Float32Array(bgW * bgH);
    for (let y = 0; y < bgH; y++) {
      for (let x = 0; x < bgW; x++) {
        let sum = 0;
        let cnt = 0;
        for (let dy = -2; dy <= 2; dy++) {
          const yy = Math.max(0, Math.min(bgH - 1, y + dy));
          for (let dx = -2; dx <= 2; dx++) {
            const xx = Math.max(0, Math.min(bgW - 1, x + dx));
            sum += dilated[yy * bgW + xx];
            cnt++;
          }
        }
        smoothBg[y * bgW + x] = sum / cnt;
      }
    }

    // 2. Normalize luminance against smooth background + document contrast curve
    const total = w * h;
    const lumBuf = new Uint8Array(total);
    const scaleX = (bgW - 1) / Math.max(1, w - 1);
    const scaleY = (bgH - 1) / Math.max(1, h - 1);

    for (let y = 0; y < h; y++) {
      const fy = y * scaleY;
      const y0 = fy | 0;
      const y1 = Math.min(bgH - 1, y0 + 1);
      const ty = fy - y0;
      const row0 = y0 * bgW;
      const row1 = y1 * bgW;

      for (let x = 0; x < w; x++) {
        const fx = x * scaleX;
        const x0 = fx | 0;
        const x1 = Math.min(bgW - 1, x0 + 1);
        const tx = fx - x0;

        const b00 = smoothBg[row0 + x0];
        const b10 = smoothBg[row0 + x1];
        const b01 = smoothBg[row1 + x0];
        const b11 = smoothBg[row1 + x1];
        const bgVal = (b00 * (1 - tx) + b10 * tx) * (1 - ty) + (b01 * (1 - tx) + b11 * tx) * ty;

        const idx = y * w + x;
        const p = idx * 4;
        const lum = 0.299 * data[p] + 0.587 * data[p + 1] + 0.114 * data[p + 2];

        // Shadow-flattened value (paper approaches ~250)
        let norm = (lum / Math.max(45, bgVal)) * 250;

        // Soft document tone curve: clean white paper, dark crisp ink, safe for QR codes
        if (norm >= 224) {
          norm = 255;
        } else if (norm <= 85) {
          norm = norm * 0.55;
        } else {
          // Stretch [85..224] -> [47..255] with slight gamma boost for text clarity
          const t = (norm - 85) / (224 - 85);
          const curved = Math.pow(t, 1.18);
          norm = 47 + curved * (255 - 47);
        }

        lumBuf[idx] = norm < 0 ? 0 : (norm > 255 ? 255 : norm | 0);
      }
    }

    // 3. Mild 3x3 unsharp mask (strength 0.42) for crisp small digits & QR modules
    const strength = 0.42;
    for (let y = 0; y < h; y++) {
      const ym = y > 0 ? y - 1 : 0;
      const yp = y + 1 < h ? y + 1 : h - 1;
      for (let x = 0; x < w; x++) {
        const xm = x > 0 ? x - 1 : 0;
        const xp = x + 1 < w ? x + 1 : w - 1;
        const idx = y * w + x;
        const center = lumBuf[idx];
        const avg = (
          lumBuf[ym * w + x] +
          lumBuf[yp * w + x] +
          lumBuf[y * w + xm] +
          lumBuf[y * w + xp]
        ) * 0.25;
        let v = Math.round(center + (center - avg) * strength);
        if (v < 0) v = 0;
        else if (v > 255) v = 255;
        const p = idx * 4;
        data[p] = v;
        data[p + 1] = v;
        data[p + 2] = v;
        data[p + 3] = 255;
      }
    }

    ctx.putImageData(imgData, 0, 0);
  }

  function canvasToBlob(canvas) {
    return new Promise((resolve) => {
      canvas.toBlob(
        (blob) => {
          if (blob && blob.size > 0 && blob.type === 'image/webp') {
            resolve({ blob, ext: 'webp', mime: 'image/webp' });
            return;
          }
          canvas.toBlob(
            (jpgBlob) => {
              resolve({ blob: jpgBlob || blob, ext: 'jpg', mime: 'image/jpeg' });
            },
            'image/jpeg',
            0.88
          );
        },
        'image/webp',
        0.86
      );
    });
  }

  /**
   * Main entry point:
   * options = {
   *   mode: 'scan' | 'original',   // default 'scan'
   *   rotateDeg: 0 | 90 | 180 | 270,
   *   cropOverride: null | { left, top, right, bottom }  // normalized [0..1]
   * }
   * Returns { file, blob, bounds, autoDetected, width, height, originalSize, finalSize }
   */
  async function processFile(rawFile, options = {}) {
    const mode = options.mode === 'original' ? 'original' : 'scan';
    const rotateDeg = Number(options.rotateDeg || 0);
    const cropOverride = options.cropOverride || null;

    const drawable = await loadDrawableImage(rawFile);
    try {
      const rotatedCanvas = renderRotatedCanvas(drawable, rotateDeg);

      // Compute auto-crop bounds (even in original mode so sliders know the auto suggestion)
      const autoBounds = detectReceiptBounds(rotatedCanvas);

      let activeBounds;
      if (cropOverride) {
        activeBounds = {
          left: Math.max(0, Math.min(0.45, Number(cropOverride.left || 0))),
          top: Math.max(0, Math.min(0.45, Number(cropOverride.top || 0))),
          right: Math.max(0.55, Math.min(1, Number(cropOverride.right ?? 1))),
          bottom: Math.max(0.55, Math.min(1, Number(cropOverride.bottom ?? 1))),
        };
      } else if (mode === 'scan') {
        activeBounds = autoBounds;
      } else {
        activeBounds = { left: 0, top: 0, right: 1, bottom: 1 };
      }

      const sx = Math.round(activeBounds.left * rotatedCanvas.width);
      const sy = Math.round(activeBounds.top * rotatedCanvas.height);
      const sw = Math.max(32, Math.round((activeBounds.right - activeBounds.left) * rotatedCanvas.width));
      const sh = Math.max(32, Math.round((activeBounds.bottom - activeBounds.top) * rotatedCanvas.height));

      const outCanvas = document.createElement('canvas');
      outCanvas.width = sw;
      outCanvas.height = sh;
      const outCtx = outCanvas.getContext('2d', { willReadFrequently: true });
      outCtx.drawImage(rotatedCanvas, sx, sy, sw, sh, 0, 0, sw, sh);

      if (mode === 'scan') {
        enhanceReceiptCanvas(outCanvas);
      }

      const { blob, ext, mime } = await canvasToBlob(outCanvas);
      const baseName = (rawFile.name || 'receipt').replace(/\.[^.]+$/, '');
      const suffix = mode === 'scan' ? '_scan' : '_opt';
      const outFile = new File([blob], `${baseName}${suffix}.${ext}`, {
        type: mime,
        lastModified: Date.now(),
      });

      return {
        file: outFile,
        blob,
        bounds: activeBounds,
        autoBounds,
        autoDetected: Boolean(autoBounds.detected),
        width: sw,
        height: sh,
        originalSize: rawFile.size,
        finalSize: outFile.size,
      };
    } finally {
      drawable.cleanup();
    }
  }

  window.ReceiptScanner = {
    processFile,
  };
})();
