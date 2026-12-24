# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Joolim Lee
"""Independent line-of-sight reference (R3) used to check the plugin engine.

A straight line is drawn from the observer to every cell centre. The surface height is
interpolated linearly wherever the line crosses a grid row or column. Flat earth, metres.
"""
import numpy as np


def visible(dem, row, col, eye, radius, cell):
    yy, xx = np.mgrid[0:dem.shape[0], 0:dem.shape[1]]
    d = np.hypot(xx - col, yy - row) * cell
    r, c = np.nonzero((d <= radius) & (d > 0))
    z0 = dem[row, col] + eye
    dr, dc = r - row, c - col
    dist = np.hypot(dr, dc) * cell
    top = np.full(len(r), -np.inf)
    for down in (True, False):
        a, b, a0, b0, size = (dr, dc, row, col, dem.shape[1]) if down else (dc, dr, col, row, dem.shape[0])
        n, sign = np.abs(a), np.sign(a)
        for k in range(1, n.max() if len(n) else 0):
            i = np.nonzero(n > k)[0]
            t = k / n[i]
            p, q = a0 + sign[i] * k, b0 + b[i] * t
            f = np.floor(q).astype(int)
            w, g = q - f, np.minimum(f + 1, size - 1)
            z = dem[p, f] * (1 - w) + dem[p, g] * w if down else dem[f, p] * (1 - w) + dem[g, p] * w
            top[i] = np.maximum(top[i], (z - z0) / (t * dist[i]))
    out = np.zeros(dem.shape, bool)
    out[r, c] = (dem[r, c] - z0) / dist >= top - 1e-12
    out[row, col] = True
    return out, d <= radius
