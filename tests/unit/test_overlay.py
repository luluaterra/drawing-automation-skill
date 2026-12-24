import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import ezdxf


class OverlayTests(unittest.TestCase):
    def run_merge(self, root, source, target, floors):
        config = root / 'floors.json'
        config.write_text(json.dumps({'floors': floors}), encoding='utf-8')
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parents[2] / 'scripts' /
                                 'merge_device_into_target.py'), str(source), str(target),
             str(root / 'output.dxf'), '--only', 'DEV', '--floor-plan', str(config),
             '--label-re', r'^(\d+)-\d+AT\d+$', '--report-json', str(root / 'report.json'),
             '--no-oda-check'],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
        )
        return result

    def make_inputs(self, root):
        source = ezdxf.new('R2010')
        source.layers.add('DEV')
        source.modelspace().add_blockref(
            source.blocks.new('CABINET').name, (10, 10), dxfattribs={'layer': 'DEV'})
        source.blocks['CABINET'].add_lwpolyline([(0, 0), (2, 0), (2, 2), (0, 2)], close=True)
        for text, point in [('1-1AT1', (12, 10)), ('2-1AT1', (112, 10)),
                            ('2-1AT1', (115, 10)), ('3-1AT1', (118, 10))]:
            source.modelspace().add_text(text, dxfattribs={
                'layer': 'DEV', 'insert': point, 'height': 1})
        source.modelspace().add_line((110, 10), (112, 10), dxfattribs={'layer': 'DEV'})
        target = ezdxf.new('R2010')
        target.modelspace().add_line((-1, -1), (-2, -2))
        source.saveas(root / 'source.dxf')
        target.saveas(root / 'target.dxf')
        return root / 'source.dxf', root / 'target.dxf'

    def floors(self):
        return [
            {'floor': 'F1', 'source_bbox': [0, 0, 50, 50],
             'target_bbox': [1000, 0, 1050, 50], 'offset': [1000, 0],
             'target_layer': 'LIGHT_F1', 'visible': True},
            {'floor': 'F2', 'source_bbox': [100, 0, 150, 50],
             'target_bbox': [1000, 0, 1050, 50], 'offset': [900, 0],
             'target_layer': 'LIGHT_F2', 'visible': False},
        ]

    def test_per_floor_offsets_shared_background_and_conflicts(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source, target = self.make_inputs(root)
            result = self.run_merge(root, source, target, self.floors())
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            doc = ezdxf.readfile(root / 'output.dxf')
            texts = list(doc.modelspace().query('TEXT'))
            self.assertEqual([round(e.dxf.insert.x) for e in texts], [1012, 1012, 1015, 1018])
            self.assertEqual(len([e for e in texts if '待核' in e.dxf.layer]), 3)
            self.assertTrue(doc.layers.get('LIGHT_F2').is_off())
            self.assertTrue(doc.layers.get('LIGHT_F2_箱号待核').is_off())
            report = json.loads((root / 'report.json').read_text(encoding='utf-8'))
            self.assertEqual(len(report['conflicts']), 3)
            self.assertEqual(report['preservation']['original_entities'], 1)

    def test_overlapping_source_windows_refuse_output(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source, target = self.make_inputs(root)
            floors = self.floors()
            floors[1]['source_bbox'] = [0, 0, 150, 50]
            result = self.run_merge(root, source, target, floors)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / 'output.dxf').exists())

    def test_nonfinite_offset_refuses_output(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source, target = self.make_inputs(root)
            floors = self.floors()
            floors[0]['offset'] = [float('nan'), 0]
            result = self.run_merge(root, source, target, floors)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / 'output.dxf').exists())

    def test_layer_names_and_generated_review_layers_cannot_collide(self):
        for second_layer in ('light_f1', 'light_f1_箱号待核'):
            with self.subTest(second_layer=second_layer), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                source, target = self.make_inputs(root)
                floors = self.floors()
                floors[1]['target_layer'] = second_layer
                floors[1]['visible'] = True
                result = self.run_merge(root, source, target, floors)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse((root / 'output.dxf').exists())

    def test_nested_annotations_are_transformed_and_only_conflicting_instance_is_marked(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _, target = self.make_inputs(root)
            source = ezdxf.new('R2010')
            source.layers.add('DEV')
            inner = source.blocks.new('LABELS')
            label = inner.add_text('2-1AT1', dxfattribs={'insert': (30, 0), 'height': 1})
            inner.add_mtext('note', dxfattribs={'insert': (0, 25), 'char_height': 1})
            inner.add_leader([(0, 0), (0, 25)])
            outer = source.blocks.new('CABINET')
            outer.add_blockref('LABELS', (5, 0))
            first = source.modelspace().add_blockref('CABINET', (10, 10), dxfattribs={
                'layer': 'DEV', 'rotation': 90, 'xscale': 2, 'yscale': 2})
            source.modelspace().add_blockref('CABINET', (110, 10), dxfattribs={'layer': 'DEV'})
            source.saveas(root / 'source.dxf')

            result = self.run_merge(root, root / 'source.dxf', target, self.floors())
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = json.loads((root / 'report.json').read_text(encoding='utf-8'))
            self.assertEqual(report['status'], 'review')
            self.assertEqual(len(report['conflicts']), 1)
            conflict = report['conflicts'][0]
            self.assertEqual(conflict['source_handle'], first.dxf.handle)
            self.assertEqual(conflict['source_annotation_handle'], label.dxf.handle)
            self.assertEqual(conflict['text'], '2-1AT1')
            first_issues = [item for item in report['annotations'] if item['floor'] == 'F1']
            self.assertEqual({item['type'] for item in first_issues}, {'TEXT', 'MTEXT', 'LEADER'})
            text_issue = next(item for item in first_issues if item['type'] == 'TEXT')
            self.assertGreater(text_issue['bbox'][0], 1005)
            self.assertLess(text_issue['bbox'][2], 1015)
            self.assertGreater(text_issue['bbox'][1], 79)
            out = ezdxf.readfile(root / 'output.dxf')
            inserts = list(out.modelspace().query('INSERT'))
            self.assertEqual([entity.dxf.layer for entity in inserts],
                             ['LIGHT_F1_箱号待核', 'LIGHT_F2'])
            for block in out.blocks:
                if not block.is_any_layout:
                    self.assertFalse(any('待核' in entity.dxf.layer for entity in block))

    def test_cyclic_block_reference_refuses_output(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _, target = self.make_inputs(root)
            source = ezdxf.new('R2010')
            source.layers.add('DEV')
            block = source.blocks.new('LOOP')
            block.add_text('1-1AT1', dxfattribs={'height': 1})
            block.add_blockref('LOOP', (0, 0))
            source.modelspace().add_blockref('LOOP', (10, 10), dxfattribs={'layer': 'DEV'})
            source.saveas(root / 'source.dxf')
            result = self.run_merge(root, root / 'source.dxf', target, self.floors())
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse((root / 'output.dxf').exists())
            self.assertIn('循环块引用', result.stdout + result.stderr)

    def test_nonuniformly_scaled_block_text_requires_review(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _, target = self.make_inputs(root)
            source = ezdxf.new('R2010')
            source.layers.add('DEV')
            block = source.blocks.new('CABINET')
            block.add_text('note', dxfattribs={'height': 1})
            source.modelspace().add_blockref('CABINET', (10, 10), dxfattribs={
                'layer': 'DEV', 'xscale': 2, 'yscale': 1})
            source.saveas(root / 'source.dxf')
            result = self.run_merge(root, root / 'source.dxf', target, self.floors())
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = json.loads((root / 'report.json').read_text(encoding='utf-8'))
            self.assertEqual(report['status'], 'review')
            self.assertIn('非等比缩放', report['annotations'][0]['reason'])

    def test_array_block_annotations_are_checked_at_each_grid_position(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _, target = self.make_inputs(root)
            source = ezdxf.new('R2010')
            source.layers.add('DEV')
            block = source.blocks.new('CABINET')
            block.add_text('1-1AT1', dxfattribs={'height': 1})
            source.modelspace().add_blockref('CABINET', (10, 10), dxfattribs={
                'layer': 'DEV', 'column_count': 2, 'column_spacing': 100})
            source.saveas(root / 'source.dxf')
            result = self.run_merge(root, root / 'source.dxf', target, self.floors())
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = json.loads((root / 'report.json').read_text(encoding='utf-8'))
            self.assertEqual(len(report['conflicts']), 2)
            self.assertEqual(len(report['annotations']), 1)
            self.assertGreater(report['annotations'][0]['bbox'][0], 1100)

    def test_dimension_blocks_have_independent_floor_offsets(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _, target = self.make_inputs(root)
            source = ezdxf.new('R2010', setup=True)
            source.layers.add('DEV')
            for x in (0, 100):
                dimension = source.modelspace().add_linear_dim(
                    base=(x, 10), p1=(x, 0), p2=(x + 10, 0), dxfattribs={'layer': 'DEV'})
                dimension.render()
            source.saveas(root / 'source.dxf')
            floors = self.floors()
            floors[0]['source_bbox'] = [-1, -1, 50, 50]
            floors[1]['source_bbox'] = [99, -1, 150, 50]
            result = self.run_merge(root, root / 'source.dxf', target, floors)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            doc = ezdxf.readfile(root / 'output.dxf')
            dimensions = list(doc.modelspace().query('DIMENSION'))
            self.assertEqual(len(dimensions), 2)
            for dimension in dimensions:
                self.assertEqual(round(dimension.dxf.defpoint.x), 1000)
                line_xs = [e.dxf.start.x for e in doc.blocks[dimension.dxf.geometry]
                           if e.dxftype() == 'LINE']
                self.assertTrue(line_xs)
                self.assertGreaterEqual(min(line_xs), 999)

    def test_annotation_outside_is_reported_without_moving_device(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source, target = self.make_inputs(root)
            doc = ezdxf.readfile(source)
            doc.modelspace().add_text('1-2AT1', dxfattribs={
                'layer': 'DEV', 'insert': (49, 10), 'height': 3})
            doc.modelspace().add_leader([(40, 10), (49, 10), (55, 12)],
                                        dxfattribs={'layer': 'DEV'})
            doc.saveas(source)
            result = self.run_merge(root, source, target, self.floors())
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = json.loads((root / 'report.json').read_text(encoding='utf-8'))
            self.assertTrue(report['annotations'])
            out = ezdxf.readfile(root / 'output.dxf')
            device = next(iter(out.modelspace().query('INSERT')))
            self.assertEqual(tuple(device.dxf.insert), (1010, 10, 0))

    def test_import_preserves_original_target_entity_bytes(self):
        from skillcore.raw_dxf import verify_target_records
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source, target = self.make_inputs(root)
            original = target.read_bytes().replace(b' 10\n-1.0\n', b' 10\n-1.00000\n')
            target.write_bytes(original)
            result = self.run_merge(root, source, target, self.floors())
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = verify_target_records(target, root / 'output.dxf')
            self.assertTrue(report['entities_match'])
            self.assertEqual(target.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
