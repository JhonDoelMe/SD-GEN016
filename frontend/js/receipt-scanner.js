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
   *
   * Uses row-wise (left↔right edge) and column-wise (top↔bottom edge) local
   * background interpolation + color/brightness/coolness contrast + Otsu
   * thresholding + projection profile trimming. This cancels top-to-bottom
   * lighting gradients and cleanly separates thermal paper from light/wooden/dark desks.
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

    // 1. Sample left & right 5% border strips per row y
    const stripX = Math.max(2, Math.round(w * 0.05));
    const rowLR = new Float32Array(h), rowLG = new Float32Array(h), rowLB = new Float32Array(h);
    const rowRR = new Float32Array(h), rowRG = new Float32Array(h), rowRB = new Float32Array(h);
    for (let y = 0; y < h; y++) {
      let lr = 0, lg = 0, lb = 0, rr = 0, rg = 0, rb = 0;
      const rowOff = y * w * 4;
      for (let x = 0; x < stripX; x++) {
        const lp = rowOff + x * 4;
        lr += data[lp]; lg += data[lp + 1]; lb += data[lp + 2];
        const rp = rowOff + (w - 1 - x) * 4;
        rr += data[rp]; rg += data[rp + 1]; rb += data[rp + 2];
      }
      rowLR[y] = lr / stripX; rowLG[y] = lg / stripX; rowLB[y] = lb / stripX;
      rowRR[y] = rr / stripX; rowRG[y] = rg / stripX; rowRB[y] = rb / stripX;
    }

    // 2. Sample top & bottom 5% border strips per column x
    const stripY = Math.max(2, Math.round(h * 0.05));
    const colTR = new Float32Array(w), colTG = new Float32Array(w), colTB = new Float32Array(w);
    const colBR = new Float32Array(w), colBG = new Float32Array(w), colBB = new Float32Array(w);
    for (let x = 0; x < w; x++) {
      let tr = 0, tg = 0, tb = 0, br = 0, bg = 0, bb = 0;
      for (let y = 0; y < stripY; y++) {
        const tp = (y * w + x) * 4;
        tr += data[tp]; tg += data[tp + 1]; tb += data[tp + 2];
        const bp = ((h - 1 - y) * w + x) * 4;
        br += data[bp]; bg += data[bp + 1]; bb += data[bp + 2];
      }
      colTR[x] = tr / stripY; colTG[x] = tg / stripY; colTB[x] = tb / stripY;
      colBR[x] = br / stripY; colBG[x] = bg / stripY; colBB[x] = bb / stripY;
    }

    // 3. Per-pixel paper-over-background score (immune to lighting gradients)
    const total = w * h;
    const scores = new Uint8Array(total);
    const invWm1 = 1 / Math.max(1, w - 1);
    const invHm1 = 1 / Math.max(1, h - 1);

    for (let y = 0; y < h; y++) {
      const ty = y * invHm1;
      const lr = rowLR[y], lg = rowLG[y], lb = rowLB[y];
      const rr = rowRR[y], rg = rowRG[y], rb = rowRB[y];

      for (let x = 0; x < w; x++) {
        const tx = x * invWm1;
        const idx = y * w + x;
        const p = idx * 4;
        const r = data[p], g = data[p + 1], b = data[p + 2];

        // Row-interpolated background difference
        const rbr = lr * (1 - tx) + rr * tx;
        const rbg = lg * (1 - tx) + rg * tx;
        const rbb = lb * (1 - tx) + rb * tx;
        const rdr = r - rbr, rdg = g - rbg, rdb = b - rbb;
        const rDist = Math.sqrt(rdr * rdr + rdg * rdg + rdb * rdb);
        const rLum = 0.299 * rdr + 0.587 * rdg + 0.114 * rdb;
        const rBlue = (rdb - rdr) * 1.4;
        const rowScore = Math.max(0, rLum * 0.9 + rBlue + rDist * 0.45);

        // Column-interpolated background difference
        const cbr = colTR[x] * (1 - ty) + colBR[x] * ty;
        const cbg = colTG[x] * (1 - ty) + colBG[x] * ty;
        const cbb = colTB[x] * (1 - ty) + colBB[x] * ty;
        const cdr = r - cbr, cdg = g - cbg, cdb = b - cbb;
        const cDist = Math.sqrt(cdr * cdr + cdg * cdg + cdb * cdb);
        const cLum = 0.299 * cdr + 0.587 * cdg + 0.114 * cdb;
        const cBlue = (cdb - cdr) * 1.4;
        const colScore = Math.max(0, cLum * 0.9 + cBlue + cDist * 0.45);

        const combined = Math.max(rowScore, colScore);
        scores[idx] = combined > 255 ? 255 : combined | 0;
      }
    }

    const threshold = Math.max(20, computeOtsuThreshold(scores));
    const mask = new Uint8Array(total);
    let fgCount = 0;
    for (let i = 0; i < total; i++) {
      if (scores[i] >= threshold) {
        mask[i] = 1;
        fgCount++;
      }
    }

    const fgRatio = fgCount / total;
    if (fgRatio < 0.06 || fgRatio > 0.92) {
      return { left: 0, top: 0, right: 1, bottom: 1, detected: false };
    }

    // 4. Projection profile trimming (removes isolated desk glare or thin streaks)
    const rowDensity = new Float32Array(h);
    const colDensity = new Float32Array(w);
    let maxRowD = 0;
    let maxColD = 0;
    for (let y = 0; y < h; y++) {
      let rs = 0;
      const rowOff = y * w;
      for (let x = 0; x < w; x++) {
        if (mask[rowOff + x]) {
          rs++;
          colDensity[x]++;
        }
      }
      rowDensity[y] = rs / w;
      if (rowDensity[y] > maxRowD) maxRowD = rowDensity[y];
    }
    for (let x = 0; x < w; x++) {
      colDensity[x] /= h;
      if (colDensity[x] > maxColD) maxColD = colDensity[x];
    }

    if (maxRowD < 0.12 || maxColD < 0.12) {
      return { left: 0, top: 0, right: 1, bottom: 1, detected: false };
    }

    let minY = 0;
    while (minY < h && rowDensity[minY] < maxRowD * 0.32) minY++;
    let maxY = h - 1;
    while (maxY > minY && rowDensity[maxY] < maxRowD * 0.32) maxY--;

    let minX = 0;
    while (minX < w && colDensity[minX] < maxColD * 0.28) minX++;
    let maxX = w - 1;
    while (maxX > minX && colDensity[maxX] < maxColD * 0.28) maxX--;

    const boxW = (maxX - minX + 1) / w;
    const boxH = (maxY - minY + 1) / h;
    const boxAreaRatio = boxW * boxH;

    if (boxAreaRatio < 0.10 || boxAreaRatio > 0.94 || boxW < 0.16 || boxH < 0.16) {
      return { left: 0, top: 0, right: 1, bottom: 1, detected: false };
    }

    // Tight, safe 2% margin around the receipt edges
    const padX = Math.max(0.015, boxW * 0.025);
    const padY = Math.max(0.012, boxH * 0.018);
    const left = Math.max(0, minX / w - padX);
    const right = Math.min(1, (maxX + 1) / w + padX);
    const top = Math.max(0, minY / h - padY);
    const bottom = Math.min(1, (maxY + 1) / h + padY);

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
