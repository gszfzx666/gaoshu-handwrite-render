"""随手写字形和二维分式边界回归检查。运行 python scripts/verify_note.py。"""
import random
import sys
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import handwrite_local as hw


class NoteTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(hw._use_cjk_font_context(font_style='zx', scribble_mode='off'))

    def test_corrections_preserve_original_tokens(self):
        lines = ['习题 4.1', 'f(x)=2x+3x', 'y=x²−1', '∫sin x dx', 'I=cos t+1',
                 '原式=5x+1', 'x³−1=0', 'f(x)=tan x', '答案：2x+3x', 'I=sin x+C']
        for mode, count in [('off', 0), ('low', 1), ('auto', 1), ('high', 2)]:
            with self.subTest(mode=mode), hw._use_cjk_font_context(font_style='zx', scribble_mode=mode):
                rng = random.Random(2)
                original = [hw._tokenize_line_2d(line, 28, rng, gel_style=True) for line in lines]
                rows = [('row', list(row), 0, 0) for row in original]
                hw._apply_page_corrections(rows, 28, rng, 820, 390)
                marked = []
                for i, (_, row, *_) in enumerate(rows):
                    clean = [t for t in row if t[0] != 'note_slip']
                    self.assertEqual(clean, original[i])
                    if len(clean) != len(row):
                        self.assertNotIn(i, (0, 8, 9))
                        marked.append(i)
                self.assertEqual(len(marked), count)

    def test_pressure_changes_ink_coverage(self):
        def coverage(pressure):
            rng = random.Random(2)
            layer = Image.new('RGBA', (110, 110))
            flow = hw._new_hand_flow(rng)
            flow['press'] = pressure
            hw._draw_note_letter(layer, 'x', 36, 69, 32, rng, 1, (20, 20, 20), flow)
            return sum(layer.getchannel('A').tobytes())
        self.assertLess(coverage(0.76), coverage(1))
        self.assertLess(coverage(1), coverage(1.27))

    def test_custom_paper(self):
        import io
        paper = Path(hw.PAPER_SRC) / 'line_green.png'
        data = hw.render_pages('令 t=x³，dt=3x² dx', paper='custom_paper',
                               custom_paper=str(paper), seed=13, camera_fx='off')
        self.assertEqual(len(data), 1)
        with Image.open(io.BytesIO(data[0])) as page:
            page.verify()

    def test_formula_boundaries(self):
        for text, expected in [
            ('∫1/u²du', 'i frac d u'),
            ('∫1/x²dx', 'i frac d x'),
            ('∫dx/(sin xcos x)', 'i frac'),
            ('1/du', 'frac'),
            ('1/n²→0', 'frac → 0'),
            ('|x−1|/(x−1)', 'frac'),
            ('|1/n²−0|', '| frac m 0 |'),
            ('-1/u+C', 'm frac + C'),
        ]:
            with self.subTest(text=text):
                row = hw._tokenize_line_2d(text, 34, random.Random(7), gel_style=True)
                got = [v if k == 'c' else k for k, v, *_ in row]
                self.assertEqual(got, expected.split())

    def test_notebook_blocks(self):
        rows = ['习题 4.1', '（6）积分', '=x', '(7)求导', '（10）证明', '(101)讨论']
        groups = hw._group_homework_blocks(rows)
        self.assertEqual(groups, [[rows[0]], rows[1:3], [rows[3]], [rows[4]], [rows[5]]])
        self.assertFalse(hw._is_subproblem_start('(x+1)²'))
        self.assertFalse(hw._is_subproblem_start('（说明）'))

    def test_handwritten_variants(self):
        def draw(ch, size, seed):
            rng = random.Random(seed)
            layer = Image.new('RGBA', (size * 3, size * 3))
            hw._draw_note_letter(layer, ch, size, 2 * size, size, rng, 1.0,
                                 (20, 20, 20), hw._new_hand_flow(rng))
            self.assertIsNotNone(layer.getbbox())
            return layer.getchannel('A').tobytes()

        for ch in hw._NOTE_PATHS:
            for size in (16, 34, 48):
                with self.subTest(ch=ch, size=size):
                    a = draw(ch, size, 1)
                    self.assertEqual(a, draw(ch, size, 1))
                    self.assertNotEqual(a, draw(ch, size, 2))


if __name__ == '__main__':
    unittest.main()
