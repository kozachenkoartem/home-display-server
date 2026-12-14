from io import BytesIO

from PIL import Image, ImageDraw

from .font import glyph

WIDTH, HEIGHT = 140, 32


class Canvas:
    def __init__(self, width=WIDTH, height=HEIGHT):
        self.image = Image.new('1', (width, height), 0)
        self.draw = ImageDraw.Draw(self.image)

    def line(self, xy, fill=1, width=1):
        self.draw.line(xy, fill=fill, width=width)

    def rectangle(self, xy, fill=None, outline=1):
        self.draw.rectangle(xy, fill=fill, outline=outline)

    def ellipse(self, xy, fill=None, outline=1):
        self.draw.ellipse(xy, fill=fill, outline=outline)

    def paste(self, image, xy):
        self.image.paste(image.convert('1'), xy)

    def text(self, xy, value, scale=1):
        x, y = xy
        for character in value.upper():
            for row, bits in enumerate(glyph(character)):
                for col, bit in enumerate(bits):
                    if bit == '1':
                        self.draw.rectangle((x + col * scale, y + row * scale,
                                             x + (col + 1) * scale - 1, y + (row + 1) * scale - 1), fill=1)
            x += 6 * scale

    @staticmethod
    def text_size(value, scale=1):
        return (max(0, len(value) * 6 - 1) * scale, 7 * scale)

    def png(self):
        output = BytesIO()
        self.image.save(output, format='PNG')
        return output.getvalue()

    def framebuffer(self):
        pixels = list(self.image.getdata())
        result = bytearray((len(pixels) + 7) // 8)
        for index, pixel in enumerate(pixels):
            if pixel:
                result[index // 8] |= 1 << (7 - index % 8)
        return bytes(result)


def unpack(data, width=WIDTH, height=HEIGHT):
    if width <= 0 or height <= 0 or len(data) != (width * height + 7) // 8:
        raise ValueError('Invalid framebuffer dimensions or length')
    image = Image.new('1', (width, height))
    image.putdata([255 if data[i // 8] & (1 << (7 - i % 8)) else 0 for i in range(width * height)])
    return image
