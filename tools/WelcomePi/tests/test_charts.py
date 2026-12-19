from datetime import datetime
from itertools import combinations
from unittest import TestCase
from unittest.mock import patch

from bson import ObjectId

from welcomepi.cloud import cloud_labels, cloud_layout, ranked_skills
from welcomepi.data import Skill
from welcomepi.render import Canvas, render
from welcomepi.state import Screen, UTC


class Charts(TestCase):
    def test_skills_header_and_retap_hint_follow_the_displayed_window(self):
        screen = Screen(0)
        screen.show_information("skills", "AB", 0)
        for days, following in ((1, 3), (3, 30), (7, 30), (30, 60), (60, 90), (90, None)):
            with self.subTest(days=days):
                screen.skills_days = days
                with patch.object(Canvas, "text", autospec=True, side_effect=Canvas.text) as labels:
                    render((800, 480), screen, datetime.now(UTC), {"information": ()})
                text = [c.args[3] for c in labels.call_args_list]
                period = "24 hours" if days == 1 else f"{days} days"
                self.assertIn(f"New tool checkouts  ·  Past {period}", text)
                hints = [label for label in text if label.startswith("Tap again")]
                self.assertEqual(hints, [f"Tap again for {following} days"] if following else [])

    def test_cloud_prioritizes_score_then_underrepresented_shop(self):
        rows = [Skill("Saw", "Wood", "1", 5000), Skill("Lathe", "Wood", "1", 1),
                Skill("Mill", "Metal", "2", 1), Skill("Drill", "Metal", "2", 1)]
        self.assertEqual([s.name for s in ranked_skills(rows)], ["Saw", "Drill", "Mill", "Lathe"])
        layout, missing = cloud_layout(rows, 20, 700, 300, 1)
        self.assertEqual(missing, 0)
        self.assertEqual(sorted(word.size for _, _, cluster in layout for _, _, word in cluster.words),
                         [20, 20, 20, 60])
        self.assertEqual({cluster.shop: len(cluster.words) for _, _, cluster in layout}, {"Wood": 2, "Metal": 2})

    def test_skills_font_size_bold_and_overflow_follow_score_in_both_orientations(self):
        recent = Skill("Lathe", "Wood", "1", 1, 10)
        old = Skill("Saw", "Wood", "1", 5, 5)
        live = Skill("Mill", "Metal", "2", 1, 1001, ObjectId())
        rival = Skill("Press", "Metal", "2", 1000, 1000)
        for width, height in ((1150, 500), (620, 950)):
            def words(rows):
                layout, missing = cloud_layout(rows, 20, width, height, 1)
                return {word.name: word for _, _, cluster in layout for _, _, word in cluster.words}, missing

            pair, _ = words((old, recent))
            self.assertGreater(pair["Lathe"].size, pair["Saw"].size)
            self.assertTrue(pair["Lathe"].bold)
            self.assertFalse(pair["Saw"].bold)
            sparse, _ = words((old, rival, live))
            self.assertGreaterEqual(sparse["Mill"].size - sparse["Press"].size, round(sparse["Mill"].size / 10))
            dense, missing = words([Skill(f"Tool {i}", "Wood", "1", 50, 50) for i in range(400)] + [rival, live])
            self.assertGreater(missing, 0)
            self.assertEqual(dense["Mill"].size, max(w.size for w in dense.values()))
            self.assertTrue(dense["Mill"].bold)

    def test_shortening_and_wrapping_preserve_identifiable_tool_labels(self):
        rows = [Skill(name, "Studio", "1", 1) for name in
                ("Electric Wood Lathe Station", "Woodworking Machine", "Electric", "Metal Press", "Wood Press")]
        self.assertEqual(cloud_labels(rows, True), ["Lathe", "Woodworking", "Electric", "Metal Press", "Wood Press"])
        layout, missing = cloud_layout(rows[:1], 18, 140, 170, 2)
        self.assertEqual(missing, 0)
        word = layout[0][2].words[0][2]
        self.assertGreater(len(word.lines), 1)
        self.assertEqual(" ".join(word.lines), rows[0].name)

    def test_sparse_cloud_uses_both_axes_in_landscape_and_portrait(self):
        skills = (Skill("Mill", "Metal", "1", 60), Skill("Saw", "Metal", "1", 1))
        for width, height in ((1150, 500), (620, 950)):
            layout, missing = cloud_layout(skills, 20, width, height, 1)
            self.assertEqual(missing, 0)
            x, y, cluster = layout[0]
            boxes = [(x + dx, y + dy, x + dx + w.width, y + dy + w.height) for dx, dy, w in cluster.words]
            self.assert_separate(boxes)
            self.assertGreater(max(b[2] for b in boxes) - min(b[0] for b in boxes), width * 0.55)
            self.assertGreater(max(b[3] for b in boxes) - min(b[1] for b in boxes), height * 0.55)
            self.assertEqual({w.name: w.size for _, _, w in cluster.words}, {"Mill": 60, "Saw": 20})

    def test_equal_counts_use_equal_type_and_a_lone_tool_stays_centered(self):
        rows = [Skill("Mill", "Metal", "1", 5), Skill("Saw", "Wood", "7", 5)]
        for skills in (rows, rows[:1]):
            layout, missing = cloud_layout(skills, 20, 1150, 500, 1)
            self.assertEqual(missing, 0)
            self.assertEqual({w.size for _, _, cluster in layout for _, _, w in cluster.words}, {20})
        x, y, cluster = layout[0]
        dx, dy, word = cluster.words[0]
        self.assertAlmostEqual(x + dx + word.width / 2, 575, delta=1)
        self.assertAlmostEqual(y + dy + word.height / 2, 250, delta=1)

    def test_each_shop_forms_one_disjoint_cluster_and_ranking_survives_truncation(self):
        # Two shops intentionally share a color. Spatial groups follow shop identity.
        skills = tuple(Skill(f"Tool {i}", shop, "4", 4 if i < 4 else 2)
                       for i in range(32) for shop in ("Ceramics", "Metal", "Wood"))
        for width, height in ((1000, 550), (400, 850), (500, 200)):
            result, missing = cloud_layout(skills, 18, width, height, 2)
            shops, boxes, visible = set(), [], set()
            for x, y, cluster in result:
                self.assertNotIn(cluster.shop, shops)
                shops.add(cluster.shop)
                boxes.append((x, y, x + cluster.width, y + cluster.height))
                self.assertLessEqual(x + cluster.width, width)
                self.assertLessEqual(y + cluster.height, height)
                word_boxes = []
                for dx, dy, word in cluster.words:
                    visible.add((word.name.partition(" (")[0], cluster.shop))
                    self.assertGreaterEqual(min(dx, dy), 0)
                    self.assertLessEqual(dx + word.width, cluster.width)
                    self.assertLessEqual(dy + word.height, cluster.height)
                    word_boxes.append((dx, dy, dx + word.width, dy + word.height))
                self.assert_separate(word_boxes)
            self.assert_separate(boxes)
            ranked = list(ranked_skills(skills))
            self.assertEqual(visible, {(s.name, s.shop) for s in ranked[:len(skills) - missing]})
            self.assertEqual(result, cloud_layout(tuple(reversed(skills)), 18, width, height, 2)[0])

    def assert_separate(self, boxes):
        for (x, y, right, bottom), (x2, y2, right2, bottom2) in combinations(boxes, 2):
            self.assertTrue(right <= x2 or right2 <= x or bottom <= y2 or bottom2 <= y)

    def test_crowded_cloud_is_single_page_at_both_orientations_and_marks_exact_overflow(self):
        skills = tuple(Skill(f"Electric Metal Milling Station {i}", "Mill", "24", i+1) for i in range(400))
        screen = Screen(0)
        screen.show_information("skills", "AB", 0)
        data = {"information": skills, "shop_colors": {"24": "#f09a92"}}
        for width, height in ((1280, 720), (720, 1280)):
            size = 20
            words, missing = cloud_layout(skills, size, width - 60, height - 190, 1)
            shown = [word for _, _, cluster in words for _, _, word in cluster.words]
            self.assertGreater(missing, 0)
            self.assertEqual(len(shown) + missing, len(skills))
            self.assertTrue(all(size <= word.size <= 3 * size for word in shown))
            self.assertTrue(all("Station" not in " ".join(word.lines) for word in shown))
            frame, pages = render((width, height), screen, datetime.now(UTC), data, 0,
                                  insets=(5, 15, 10, 20), stroke=1)
            self.assertTrue(shown)
            self.assertEqual(pages, 1)
            self.assertIn((240, 154, 146), dict((color, n) for n, color in frame.getcolors(width * height)))
