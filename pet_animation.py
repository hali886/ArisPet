"""Transparent sprite-sheet playback. Qt only; no new runtime dependencies."""
import bisect
from collections import OrderedDict
import json
import math
from pathlib import Path

from PyQt5.QtCore import QPointF, QRectF, Qt
from PyQt5.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap


def _sheet_frames(sheet, cols, rows, offsets):
    """Slice along transparent gutters, retaining props that overhang a grid cell.

    Generative sheets can have a charm extending a few pixels across a nominal
    cell border. Follow the alpha gutter, rather than showing a severed charm in
    both neighbours. The original PNG remains unchanged.
    """
    image = sheet.toImage().convertToFormat(QImage.Format_RGBA8888)
    ptr = image.constBits()
    ptr.setsize(image.byteCount())
    pixels = bytes(ptr)
    stride = image.bytesPerLine()
    cw, ch = sheet.width() / cols, sheet.height() / rows
    padding = round(min(cw, ch) * 0.0625)
    radius = round(cw * 0.09)
    borders = []
    for col in range(1, cols):
        center = round(col * cw)
        candidates = sorted(range(max(0, center - radius), min(sheet.width(), center + radius)),
                            key=lambda x: abs(x - center))
        seam = []
        for y in range(sheet.height()):
            row = y * stride
            seam.append(min(candidates, key=lambda x: pixels[row + x * 4 + 3]))
        borders.append(seam)
    frames = []
    for index in range(cols * rows):
        col, row = index % cols, index // cols
        x0, y0 = round(col * cw), round(row * ch)
        y1 = round((row + 1) * ch)
        frame = QPixmap(round(cw) + padding * 2, round(ch) + padding * 2)
        frame.fill(Qt.transparent)
        clip = QPainterPath()
        clip.moveTo(0 if col == 0 else borders[col - 1][y0], y0)
        for y in range(y0, y1):
            clip.lineTo(sheet.width() if col == cols - 1 else borders[col][y], y)
        for y in range(y1 - 1, y0 - 1, -1):
            clip.lineTo(0 if col == 0 else borders[col - 1][y], y)
        clip.closeSubpath()
        painter = QPainter(frame)
        dx, dy = offsets[index] if offsets else (0, 0)
        painter.translate(padding - x0 + dx, padding - y0 + dy)
        painter.setClipPath(clip)
        painter.drawPixmap(0, 0, sheet)
        painter.end()
        frames.append(frame)
    return frames


class SpriteAnimation:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.clips = {}
        self.looping = {}
        self.cache = OrderedDict()
        self.errors = []
        try:
            manifest = json.loads((self.directory / 'manifest.json').read_text(encoding='utf-8'))
            sheets = {}
            for state, spec in manifest['clips'].items():
                try:
                    sheet = QPixmap(str(self.directory / spec['file']))
                    cols, rows = spec['grid']
                    if sheet.isNull() or cols < 1 or rows < 1:
                        raise ValueError('invalid sprite sheet')
                    offsets = spec.get('offsets', [])
                    if offsets and len(offsets) != cols * rows:
                        raise ValueError('invalid frame registration')
                    sheet_key = (spec['file'], cols, rows, tuple(map(tuple, offsets)))
                    if sheet_key not in sheets:
                        sheets[sheet_key] = _sheet_frames(sheet, cols, rows, offsets)
                    frames = sheets[sheet_key]
                    if 'frames' in spec:
                        if not spec['frames'] or any(not 0 <= i < len(frames) for i in spec['frames']):
                            raise ValueError('invalid frame selection')
                        frames = [frames[i] for i in spec['frames']]
                    timeline, ends, total = [], [], 0
                    for frame, duration in spec['timeline']:
                        if not 0 <= frame < len(frames) or duration <= 0:
                            raise ValueError('invalid animation timeline')
                        total += duration / 1000.0
                        timeline.append(frame)
                        ends.append(total)
                    if not timeline:
                        raise ValueError('empty animation timeline')
                    self.clips[state] = (frames, timeline, ends, total, spec.get('effects', []))
                    self.looping[state] = spec.get('loop', True)
                except (KeyError, TypeError, ValueError) as exc:
                    self.errors.append('%s: %s' % (state, exc))
        except (OSError, KeyError, TypeError, ValueError) as exc:
            self.errors.append(str(exc))

    def resolve(self, state):
        if state in self.clips:
            return state
        if state.endswith(('_idle', '_work')):
            base = state.rsplit('_', 1)[1]
            return base if base in self.clips else None
        # Existing optional poses keep their own artwork when present.
        if state != 'work' and not (self.directory.parent / (state + '.png')).is_file():
            return 'idle' if 'idle' in self.clips else None
        return None

    def frame_index(self, state, elapsed):
        clip = self.clips[state]
        elapsed = max(0.0, elapsed)
        if not self.looping[state] and elapsed >= clip[3]:
            return clip[1][-1]
        position = elapsed % clip[3] if self.looping[state] else elapsed
        return clip[1][bisect.bisect_right(clip[2], position)]

    def pixmap(self, state, elapsed, height, width, dpr):
        state = self.resolve(state)
        if state is None:
            return None
        index = self.frame_index(state, elapsed)
        current = self._scaled_frame(state, index, height, width, dpr)
        if not self.looping[state]:
            clip = self.clips[state]
            slot = bisect.bisect_right(clip[2], max(0.0, elapsed))
            if 0 < slot < len(clip[1]):
                age = elapsed - clip[2][slot - 1]
                if age < 0.14:
                    previous = self._scaled_frame(state, clip[1][slot - 1], height, width, dpr)
                    # Brief key-pose dissolve softens hand motion. Additive
                    # premultiplied blending keeps stationary opaque props solid.
                    blend = QPixmap(current.size())
                    blend.setDevicePixelRatio(dpr)
                    blend.fill(Qt.transparent)
                    painter = QPainter(blend)
                    weight = 0.5 - 0.5 * math.cos(math.pi * age / 0.14)
                    painter.setOpacity(1 - weight)
                    painter.drawPixmap(0, 0, previous)
                    painter.setCompositionMode(QPainter.CompositionMode_Plus)
                    painter.setOpacity(weight)
                    painter.drawPixmap(0, 0, current)
                    painter.end()
                    return blend
        return current

    def _scaled_frame(self, state, index, height, width, dpr):
        key = (state, index, int(height), int(width), round(dpr, 3))
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        source = self.clips[state][0][index]
        result = source.scaled(max(1, round(width * dpr)), max(1, round(height * dpr)),
                               Qt.KeepAspectRatio, Qt.SmoothTransformation)
        result.setDevicePixelRatio(dpr)
        self.cache[key] = result
        # Bounded across frame sets, resizing and monitor DPI changes.
        while len(self.cache) > 36:
            self.cache.popitem(last=False)
        return result

    def paint_effects(self, painter, state, elapsed, rect):
        state = self.resolve(state)
        if state is None:
            return
        painter.save()
        painter.translate(rect.topLeft())
        painter.scale(rect.width(), rect.height())
        if not self.looping.get(state, True):
            self._paint_reaction(painter, state.split('_')[0], elapsed)
        # Sparse sparks rise from the hologram in sync with device activity.
        for effect in self.clips[state][4]:
            x, y = effect['anchor']
            color = QColor(effect.get('color', '#85efff'))
            for i in range(3):
                phase = (elapsed * 0.45 + i / 3) % 1.0
                alpha = math.sin(phase * math.pi) * 0.65
                color.setAlphaF(alpha)
                painter.setPen(QPen(color, 0.0025))
                px = x + math.sin(i * 2.4 + elapsed) * 0.026
                py = y - phase * 0.09
                radius = 0.004 + 0.003 * math.sin(phase * math.pi)
                painter.drawLine(QPointF(px - radius, py), QPointF(px + radius, py))
                painter.drawLine(QPointF(px, py - radius), QPointF(px, py + radius))
        painter.restore()

    @staticmethod
    def _paint_reaction(painter, name, elapsed):
        """Continuous secondary motion between hand-drawn key poses."""
        if name == 'celebrate':
            for i in range(9):
                phase = (elapsed * 0.52 + i * 0.137) % 1
                color = QColor(('#7be9f1', '#ffdc91', '#c5acff')[i % 3])
                color.setAlphaF(math.sin(phase * math.pi) * 0.9)
                painter.setPen(QPen(color, 0.004))
                x = 0.27 + i * 0.055 + math.sin(elapsed * 2 + i) * 0.02
                y = 0.35 - phase * 0.24
                painter.drawLine(QPointF(x - 0.006, y), QPointF(x + 0.006, y))
                painter.drawLine(QPointF(x, y - 0.006), QPointF(x, y + 0.006))
        elif name == 'think':
            painter.setPen(Qt.NoPen)
            for i in range(3):
                color = QColor('#8cecff')
                color.setAlphaF(0.25 + 0.65 * (0.5 + 0.5 * math.sin(elapsed * 4 - i)))
                painter.setBrush(color)
                painter.drawEllipse(QPointF(0.67 + i * 0.028, 0.26), 0.007, 0.007)
        elif name == 'poke':
            color = QColor('#9ef1ff')
            color.setAlphaF(max(0, 1 - elapsed / 1.4))
            painter.setPen(QPen(color, 0.004))
            painter.setBrush(Qt.NoBrush)
            radius = 0.022 + min(elapsed, 1.4) * 0.025
            painter.drawEllipse(QPointF(0.70, 0.25), radius, radius)
        elif name == 'error':
            painter.setPen(QPen(QColor(246, 159, 169, int(100 + 60 * math.sin(elapsed * 3))), 0.004))
            painter.drawLine(QPointF(0.72, 0.29), QPointF(0.737, 0.307))
            painter.drawLine(QPointF(0.737, 0.29), QPointF(0.72, 0.307))
