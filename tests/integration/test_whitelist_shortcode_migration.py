"""src/migrations/20261212_whitelist_shortcodes.sql against a real PostgreSQL database.

/whitelist_emoji used to store shortcodes such as :fire: as typed, and no reaction ever matched them
(issue #111). The migration repairs what is stored. It is run by hand on production, so it has to
change only those entries and be safe to run twice.

They need HOF_TEST_DATABASE_URL, see tests/integration/database.py, and are skipped without it.
"""

import pathlib

from tests.integration.database import DatabaseTestCase, skip_without_database

MIGRATION = (pathlib.Path(__file__).resolve().parent.parent.parent / "src" / "migrations"
             / "20261212_whitelist_shortcodes.sql")


@skip_without_database
class WhitelistShortcodeMigrationTests(DatabaseTestCase):
    def store(self, guild_id, whitelist):
        self.execute("INSERT INTO server_configs (guild_id, whitelisted_emojis) VALUES (%s, %s)",
                     (guild_id, whitelist))

    def whitelist(self, guild_id):
        return self.rows("SELECT whitelisted_emojis FROM server_configs WHERE guild_id = %s", (guild_id,))[0][0]

    def migrate(self):
        self.execute(MIGRATION.read_text(encoding="utf-8"))

    def test_converts_shortcodes_and_splits_entries(self):
        self.store(1, [":star: :fire: :skull:", ":fire:", ":skull:", ":star:"])
        self.migrate()

        self.assertEqual(["⭐", "🔥", "💀"], self.whitelist(1))

    def test_converts_shortcodes_separated_by_commas(self):
        self.store(1, [":star:, :fire:", ":skull:,:star:"])
        self.migrate()

        self.assertEqual(["⭐", "🔥", "💀"], self.whitelist(1))

    def test_keeps_the_order_and_the_entries_that_already_work(self):
        self.store(1, ["😂", ":heart:", "<:pepe:123456789012345678>", "😂"])
        self.migrate()

        self.assertEqual(["😂", "❤️", "<:pepe:123456789012345678>"], self.whitelist(1))

    def test_leaves_a_shortcode_it_cannot_convert(self):
        """A custom emoji typed as :name: has no ID to match on; /get_server_config points it out."""
        self.store(1, [":pepe:", ":fire: :pepe:"])
        self.migrate()

        self.assertEqual([":pepe:", "🔥"], self.whitelist(1))

    def test_does_not_touch_whitelists_without_shortcodes(self):
        self.store(1, ["🔥", "😂", "🔥"])
        self.store(2, [])
        self.store(3, None)
        self.migrate()

        self.assertEqual(["🔥", "😂", "🔥"], self.whitelist(1))
        self.assertEqual([], self.whitelist(2))
        self.assertIsNone(self.whitelist(3))

    def test_a_second_run_changes_nothing(self):
        self.store(1, [":star: :fire:", ":pepe:", "😂"])
        self.migrate()
        first = self.whitelist(1)
        self.migrate()

        self.assertEqual([("⭐", "🔥", ":pepe:", "😂")], [tuple(first)])
        self.assertEqual(first, self.whitelist(1))
