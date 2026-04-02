import sys
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


from worker.registry_address import build_registry_search_address


class RegistrySearchAddressTests(unittest.TestCase):
    def test_keeps_clean_base_address_and_detail(self):
        self.assertEqual(
            build_registry_search_address(
                "\uacbd\uae30\ub3c4 \uc131\ub0a8\uc2dc \ubd84\ub2f9\uad6c \uad6c\ubbf8\ub85c 143",
                "701\ub3d9 101\ud638",
            ),
            "\uacbd\uae30\ub3c4 \uc131\ub0a8\uc2dc \ubd84\ub2f9\uad6c \uad6c\ubbf8\ub85c 143 701\ub3d9 101\ud638",
        )

    def test_strips_building_name_noise_from_mixed_address_road(self):
        self.assertEqual(
            build_registry_search_address(
                "\uc11c\uc6b8\ud2b9\ubcc4\uc2dc \uc131\ubd81\uad6c \uc815\ub989\ub3d9 206-110 \ubc18\uc11d\ub4dc\ub9bc\ube4c 1\uce35103\ud638",
                None,
            ),
            "\uc11c\uc6b8\ud2b9\ubcc4\uc2dc \uc131\ubd81\uad6c \uc815\ub989\ub3d9 206-110 1\uce35 103\ud638",
        )

    def test_prefers_explicit_detail_and_fills_missing_parts_from_suffix(self):
        self.assertEqual(
            build_registry_search_address(
                "\uc11c\uc6b8\ud2b9\ubcc4\uc2dc \uae08\ucc9c\uad6c \ub514\uc9c0\ud138\ub85c12\uae38 15 \ubc18\uc11d\ub4dc\ub9bc\ube4c 1\uce35103\ud638",
                "103\ud638",
            ),
            "\uc11c\uc6b8\ud2b9\ubcc4\uc2dc \uae08\ucc9c\uad6c \ub514\uc9c0\ud138\ub85c12\uae38 15 1\uce35 103\ud638",
        )

    def test_normalizes_compact_detail_spacing(self):
        self.assertEqual(
            build_registry_search_address(
                "\uc11c\uc6b8\ud2b9\ubcc4\uc2dc \uae08\ucc9c\uad6c \ub514\uc9c0\ud138\ub85c12\uae38 15",
                "\uc81c11\uce35 \uc81c1130\ud638",
            ),
            "\uc11c\uc6b8\ud2b9\ubcc4\uc2dc \uae08\ucc9c\uad6c \ub514\uc9c0\ud138\ub85c12\uae38 15 11\uce35 1130\ud638",
        )

    def test_drops_building_name_only_detail_noise(self):
        self.assertEqual(
            build_registry_search_address(
                "\uc11c\uc6b8\ud2b9\ubcc4\uc2dc \uae08\ucc9c\uad6c \ub514\uc9c0\ud138\ub85c12\uae38 15",
                "\ubc18\uc11d\ub4dc\ub9bc\ube4c",
            ),
            "\uc11c\uc6b8\ud2b9\ubcc4\uc2dc \uae08\ucc9c\uad6c \ub514\uc9c0\ud138\ub85c12\uae38 15",
        )


if __name__ == "__main__":
    unittest.main()
