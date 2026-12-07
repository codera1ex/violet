# Licensed under the MIT License.
# Violet Music


import os
import time
from collections import OrderedDict
import aiohttp
from PIL import (Image, ImageDraw, ImageEnhance,
                 ImageFilter, ImageFont, ImageOps)

from violetmusic import config
from violetmusic.helpers import Track


class Thumbnail:
    def __init__(self):
        self.rect = (914, 514)
        self.fill = (255, 255, 255)
        self.mask = Image.new("L", self.rect, 0)
        self.font1 = ImageFont.truetype("violetmusic/helpers/Raleway-Bold.ttf", 30)
        self.font2 = ImageFont.truetype("violetmusic/helpers/Inter-Light.ttf", 30)
        self.session: aiohttp.ClientSession | None = None
        self._thumb_cache: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._cache_ttl = 3600
        self._cache_max = 512

    async def start(self) -> None:
        self.session = aiohttp.ClientSession()
    async def close(self) -> None:
        await self.session.close()

    async def save_thumb(self, output_path: str, url: str) -> str:
        async with self.session.get(url) as resp:
            with open(output_path, "wb") as f: f.write(await resp.read())
        return output_path

    async def generate(self, song: Track, size=(1280, 720)) -> str:
        try:
            now = time.monotonic()
            cached = self._thumb_cache.get(song.id)
            if cached is not None:
                ts, cached_path = cached
                if now - ts < self._cache_ttl and os.path.exists(cached_path):
                    self._thumb_cache.move_to_end(song.id)
                    return cached_path
                self._thumb_cache.pop(song.id, None)

            temp = f"cache/temp_{song.id}.jpg"
            output = f"cache/{song.id}.png"
            if os.path.exists(output):
                self._thumb_cache[song.id] = (now, output)
                if len(self._thumb_cache) > self._cache_max:
                    self._thumb_cache.popitem(last=False)
                return output

            await self.save_thumb(temp, song.thumbnail)
            thumb = Image.open(temp).convert("RGBA").resize(
                size, Image.Resampling.LANCZOS,
            )
            blur = thumb.filter(ImageFilter.GaussianBlur(25))
            image = ImageEnhance.Brightness(blur).enhance(.40)

            _rect = ImageOps.fit(
                thumb, self.rect,
                method=Image.LANCZOS, centering=(0.5, 0.5),
            )
            ImageDraw.Draw(self.mask).rounded_rectangle(
                (0, 0, self.rect[0], self.rect[1]),
                radius=15,
                fill=255,
            )
            _rect.putalpha(self.mask)
            image.paste(_rect, (183, 30), _rect)

            draw = ImageDraw.Draw(image)
            draw.text(
                xy=(50, 560),
                text=f"{song.channel_name[:25]} | {song.view_count}",
                font=self.font2, fill=self.fill,
            )
            draw.text((50, 600), song.title[:50], font=self.font1, fill=self.fill)
            draw.text((40, 650), "0:01", font=self.font1)
            draw.line([(140, 670), (1160, 670)], fill=self.fill, width=5, joint="curve")
            draw.text((1185, 650), song.duration, font=self.font1, fill=self.fill)

            image.save(output)
            try: os.remove(temp)
            except Exception: pass
            self._thumb_cache[song.id] = (now, output)
            if len(self._thumb_cache) > self._cache_max:
                self._thumb_cache.popitem(last=False)
            return output
        except Exception:
            return config.DEFAULT_THUMB
