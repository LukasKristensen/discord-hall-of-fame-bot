-- Migration: turn whitelist entries typed as shortcodes into the emoji itself (issue #111)
--
-- Reason: /whitelist_emoji used to store whatever it was given. An entry such as :fire: never matches
-- a reaction, which is compared as the emoji itself, and when a server's whitelist holds nothing
-- else, no reaction counts and nothing reaches its board. The command now converts shortcodes before
-- storing them; this repairs what is already stored.
--
-- What it changes: only entries made of nothing but shortcodes, such as ':fire:',
-- ':star: :fire: :skull:' or ':star:, :fire:'. Each becomes one entry per shortcode, converted to its emoji where the
-- table below knows it, and repeated emojis are kept once, in the order first stored. A shortcode the
-- table does not know, such as a custom emoji typed as :name: without its ID, stays as it was: it
-- cannot be converted here, and /get_server_config and /troubleshoot now point it out. Entries that
-- are already emojis, and whitelists with no shortcode entry, are not touched.
--
-- Idempotent: a converted entry is no longer a shortcode, and an unknown one converts to itself, so a
-- second run changes nothing.
--
-- When: while the bot is stopped for the deploy, after the old version stops and before the new one
-- starts. The bot reads whitelists into memory at start, so the new version then starts with the
-- converted lists. Run after the new version is up, it needs a restart before the bot sees the change.
--
-- The table is a copy of src/emoji_shortcodes.py as of this migration; tests/test_validation.py checks
-- it never disagrees with it. Emojis are written as Unicode escapes so the file does not depend on the
-- client's encoding.

BEGIN;

CREATE TEMP TABLE whitelist_shortcodes (name TEXT PRIMARY KEY, emoji TEXT NOT NULL) ON COMMIT DROP;
INSERT INTO whitelist_shortcodes (name, emoji) VALUES
    ('joy', U&'\+01F602'),
    ('rofl', U&'\+01F923'),
    ('rolling_on_the_floor_laughing', U&'\+01F923'),
    ('sob', U&'\+01F62D'),
    ('skull', U&'\+01F480'),
    ('skull_crossbones', U&'\+002620\+00FE0F'),
    ('grinning', U&'\+01F600'),
    ('smiley', U&'\+01F603'),
    ('smile', U&'\+01F604'),
    ('grin', U&'\+01F601'),
    ('laughing', U&'\+01F606'),
    ('satisfied', U&'\+01F606'),
    ('sweat_smile', U&'\+01F605'),
    ('slight_smile', U&'\+01F642'),
    ('upside_down', U&'\+01F643'),
    ('melting_face', U&'\+01FAE0'),
    ('wink', U&'\+01F609'),
    ('blush', U&'\+01F60A'),
    ('innocent', U&'\+01F607'),
    ('smiling_face_with_3_hearts', U&'\+01F970'),
    ('heart_eyes', U&'\+01F60D'),
    ('star_struck', U&'\+01F929'),
    ('kissing_heart', U&'\+01F618'),
    ('smiling_face_with_tear', U&'\+01F972'),
    ('yum', U&'\+01F60B'),
    ('stuck_out_tongue', U&'\+01F61B'),
    ('stuck_out_tongue_winking_eye', U&'\+01F61C'),
    ('zany_face', U&'\+01F92A'),
    ('money_mouth', U&'\+01F911'),
    ('hugging', U&'\+01F917'),
    ('shushing_face', U&'\+01F92B'),
    ('thinking', U&'\+01F914'),
    ('saluting_face', U&'\+01FAE1'),
    ('zipper_mouth', U&'\+01F910'),
    ('face_with_raised_eyebrow', U&'\+01F928'),
    ('neutral_face', U&'\+01F610'),
    ('expressionless', U&'\+01F611'),
    ('no_mouth', U&'\+01F636'),
    ('smirk', U&'\+01F60F'),
    ('unamused', U&'\+01F612'),
    ('rolling_eyes', U&'\+01F644'),
    ('grimacing', U&'\+01F62C'),
    ('lying_face', U&'\+01F925'),
    ('relieved', U&'\+01F60C'),
    ('pensive', U&'\+01F614'),
    ('sleepy', U&'\+01F62A'),
    ('drooling_face', U&'\+01F924'),
    ('sleeping', U&'\+01F634'),
    ('mask', U&'\+01F637'),
    ('nauseated_face', U&'\+01F922'),
    ('face_vomiting', U&'\+01F92E'),
    ('sneezing_face', U&'\+01F927'),
    ('hot_face', U&'\+01F975'),
    ('cold_face', U&'\+01F976'),
    ('woozy_face', U&'\+01F974'),
    ('dizzy_face', U&'\+01F635'),
    ('exploding_head', U&'\+01F92F'),
    ('cowboy', U&'\+01F920'),
    ('partying_face', U&'\+01F973'),
    ('sunglasses', U&'\+01F60E'),
    ('nerd', U&'\+01F913'),
    ('monocle_face', U&'\+01F9D0'),
    ('confused', U&'\+01F615'),
    ('worried', U&'\+01F61F'),
    ('slight_frown', U&'\+01F641'),
    ('open_mouth', U&'\+01F62E'),
    ('hushed', U&'\+01F62F'),
    ('astonished', U&'\+01F632'),
    ('flushed', U&'\+01F633'),
    ('pleading_face', U&'\+01F97A'),
    ('face_holding_back_tears', U&'\+01F979'),
    ('frowning', U&'\+01F626'),
    ('anguished', U&'\+01F627'),
    ('fearful', U&'\+01F628'),
    ('cold_sweat', U&'\+01F630'),
    ('disappointed_relieved', U&'\+01F625'),
    ('cry', U&'\+01F622'),
    ('scream', U&'\+01F631'),
    ('confounded', U&'\+01F616'),
    ('persevere', U&'\+01F623'),
    ('disappointed', U&'\+01F61E'),
    ('sweat', U&'\+01F613'),
    ('weary', U&'\+01F629'),
    ('tired_face', U&'\+01F62B'),
    ('yawning_face', U&'\+01F971'),
    ('triumph', U&'\+01F624'),
    ('rage', U&'\+01F621'),
    ('angry', U&'\+01F620'),
    ('face_with_symbols_over_mouth', U&'\+01F92C'),
    ('smiling_imp', U&'\+01F608'),
    ('imp', U&'\+01F47F'),
    ('clown', U&'\+01F921'),
    ('poop', U&'\+01F4A9'),
    ('hankey', U&'\+01F4A9'),
    ('ghost', U&'\+01F47B'),
    ('alien', U&'\+01F47D'),
    ('robot', U&'\+01F916'),
    ('see_no_evil', U&'\+01F648'),
    ('hear_no_evil', U&'\+01F649'),
    ('speak_no_evil', U&'\+01F64A'),
    ('moyai', U&'\+01F5FF'),
    ('eyes', U&'\+01F440'),
    ('brain', U&'\+01F9E0'),
    ('thumbsup', U&'\+01F44D'),
    ('+1', U&'\+01F44D'),
    ('thumbup', U&'\+01F44D'),
    ('thumbsdown', U&'\+01F44E'),
    ('-1', U&'\+01F44E'),
    ('thumbdown', U&'\+01F44E'),
    ('ok_hand', U&'\+01F44C'),
    ('clap', U&'\+01F44F'),
    ('raised_hands', U&'\+01F64C'),
    ('open_hands', U&'\+01F450'),
    ('palms_up_together', U&'\+01F932'),
    ('handshake', U&'\+01F91D'),
    ('pray', U&'\+01F64F'),
    ('wave', U&'\+01F44B'),
    ('raised_hand', U&'\+00270B'),
    ('muscle', U&'\+01F4AA'),
    ('fingers_crossed', U&'\+01F91E'),
    ('v', U&'\+00270C\+00FE0F'),
    ('metal', U&'\+01F918'),
    ('call_me', U&'\+01F919'),
    ('punch', U&'\+01F44A'),
    ('fist', U&'\+00270A'),
    ('middle_finger', U&'\+01F595'),
    ('nail_care', U&'\+01F485'),
    ('heart', U&'\+002764\+00FE0F'),
    ('orange_heart', U&'\+01F9E1'),
    ('yellow_heart', U&'\+01F49B'),
    ('green_heart', U&'\+01F49A'),
    ('blue_heart', U&'\+01F499'),
    ('purple_heart', U&'\+01F49C'),
    ('black_heart', U&'\+01F5A4'),
    ('white_heart', U&'\+01F90D'),
    ('brown_heart', U&'\+01F90E'),
    ('pink_heart', U&'\+01FA77'),
    ('light_blue_heart', U&'\+01FA75'),
    ('grey_heart', U&'\+01FA76'),
    ('broken_heart', U&'\+01F494'),
    ('two_hearts', U&'\+01F495'),
    ('revolving_hearts', U&'\+01F49E'),
    ('heartbeat', U&'\+01F493'),
    ('heartpulse', U&'\+01F497'),
    ('sparkling_heart', U&'\+01F496'),
    ('cupid', U&'\+01F498'),
    ('gift_heart', U&'\+01F49D'),
    ('heart_on_fire', U&'\+002764\+00FE0F\+00200D\+01F525'),
    ('fire', U&'\+01F525'),
    ('star', U&'\+002B50'),
    ('star2', U&'\+01F31F'),
    ('sparkles', U&'\+002728'),
    ('dizzy', U&'\+01F4AB'),
    ('boom', U&'\+01F4A5'),
    ('collision', U&'\+01F4A5'),
    ('zap', U&'\+0026A1'),
    ('100', U&'\+01F4AF'),
    ('white_check_mark', U&'\+002705'),
    ('heavy_check_mark', U&'\+002714\+00FE0F'),
    ('x', U&'\+00274C'),
    ('exclamation', U&'\+002757'),
    ('question', U&'\+002753'),
    ('bangbang', U&'\+00203C\+00FE0F'),
    ('interrobang', U&'\+002049\+00FE0F'),
    ('warning', U&'\+0026A0\+00FE0F'),
    ('no_entry_sign', U&'\+01F6AB'),
    ('o', U&'\+002B55'),
    ('red_circle', U&'\+01F534'),
    ('green_circle', U&'\+01F7E2'),
    ('heavy_plus_sign', U&'\+002795'),
    ('heavy_minus_sign', U&'\+002796'),
    ('sos', U&'\+01F198'),
    ('new', U&'\+01F195'),
    ('cool', U&'\+01F192'),
    ('up', U&'\+01F199'),
    ('ok', U&'\+01F197'),
    ('zzz', U&'\+01F4A4'),
    ('speech_balloon', U&'\+01F4AC'),
    ('thought_balloon', U&'\+01F4AD'),
    ('musical_note', U&'\+01F3B5'),
    ('notes', U&'\+01F3B6'),
    ('bulb', U&'\+01F4A1'),
    ('pushpin', U&'\+01F4CC'),
    ('link', U&'\+01F517'),
    ('bell', U&'\+01F514'),
    ('mega', U&'\+01F4E3'),
    ('chart_with_upwards_trend', U&'\+01F4C8'),
    ('chart_with_downwards_trend', U&'\+01F4C9'),
    ('hourglass', U&'\+00231B'),
    ('alarm_clock', U&'\+0023F0'),
    ('trophy', U&'\+01F3C6'),
    ('first_place', U&'\+01F947'),
    ('second_place', U&'\+01F948'),
    ('third_place', U&'\+01F949'),
    ('medal', U&'\+01F3C5'),
    ('crown', U&'\+01F451'),
    ('gem', U&'\+01F48E'),
    ('moneybag', U&'\+01F4B0'),
    ('tada', U&'\+01F389'),
    ('confetti_ball', U&'\+01F38A'),
    ('gift', U&'\+01F381'),
    ('balloon', U&'\+01F388'),
    ('rocket', U&'\+01F680'),
    ('goat', U&'\+01F410'),
    ('cat', U&'\+01F431'),
    ('dog', U&'\+01F436'),
    ('monkey', U&'\+01F412'),
    ('chicken', U&'\+01F414'),
    ('rainbow', U&'\+01F308'),
    ('sunny', U&'\+002600\+00FE0F'),
    ('crescent_moon', U&'\+01F319'),
    ('snowflake', U&'\+002744\+00FE0F'),
    ('sweat_drops', U&'\+01F4A6'),
    ('droplet', U&'\+01F4A7'),
    ('ocean', U&'\+01F30A'),
    ('rose', U&'\+01F339'),
    ('pizza', U&'\+01F355'),
    ('popcorn', U&'\+01F37F'),
    ('cookie', U&'\+01F36A'),
    ('beer', U&'\+01F37A'),
    ('coffee', U&'\+002615'),
    ('salt', U&'\+01F9C2'),
    ('cheese', U&'\+01F9C0'),
    ('eggplant', U&'\+01F346'),
    ('peach', U&'\+01F351'),
    ('banana', U&'\+01F34C'),
    ('billed_cap', U&'\+01F9E2');

WITH entries AS (
    SELECT sc.guild_id, e.entry, e.entry_index,
           e.entry ~ '^[\s,]*(:[A-Za-z0-9_+-]{1,32}:[\s,]*)+$' AS is_shortcodes
    FROM server_configs sc
    CROSS JOIN LATERAL unnest(sc.whitelisted_emojis) WITH ORDINALITY AS e(entry, entry_index)
),
affected AS (
    SELECT DISTINCT guild_id FROM entries WHERE is_shortcodes
),
pieces AS (
    -- An entry made of shortcodes becomes one piece per shortcode, converted where the table knows it
    SELECT entries.guild_id, entries.entry_index, m.piece_index,
           COALESCE(ws.emoji, ':' || m.found[1] || ':') AS piece
    FROM entries
    CROSS JOIN LATERAL regexp_matches(entries.entry, ':([A-Za-z0-9_+-]{1,32}):', 'g')
        WITH ORDINALITY AS m(found, piece_index)
    LEFT JOIN whitelist_shortcodes ws ON ws.name = lower(m.found[1])
    WHERE entries.is_shortcodes AND entries.guild_id IN (SELECT guild_id FROM affected)
    UNION ALL
    -- Every other entry stays as it is
    SELECT guild_id, entry_index, 1, entry
    FROM entries
    WHERE NOT entries.is_shortcodes AND entries.guild_id IN (SELECT guild_id FROM affected)
),
first_seen AS (
    SELECT guild_id, piece, min(ARRAY[entry_index, piece_index]) AS first_position
    FROM pieces
    GROUP BY guild_id, piece
),
rebuilt AS (
    SELECT guild_id, array_agg(piece ORDER BY first_position) AS whitelist
    FROM first_seen
    GROUP BY guild_id
)
UPDATE server_configs sc
SET whitelisted_emojis = rebuilt.whitelist
FROM rebuilt
WHERE sc.guild_id = rebuilt.guild_id
  AND sc.whitelisted_emojis IS DISTINCT FROM rebuilt.whitelist;

COMMIT;
