"""
The most reacted post's picture or video, crossed over both Wrapped: /hof_wrapped's card and the server Wrapped
posted on each board and answered by /server_hof_wrapped. Wherever Discord can show the media, an attachment, a
sticker or a link's preview, both show it, a video playing in a media gallery; where it cannot or must not be
shown, neither does.
"""

import types
import unittest

import discord

import board_post
import hof_wrapped
import wrapped_card

from tests.test_commands import server_wrapped_row, wrapped_guild
from tests.test_wrapped_card import BEST_POST_ID, summary, walk


def attachment(url, content_type=None, spoiler=False, flags=0):
    return types.SimpleNamespace(url=url, content_type=content_type, filename=url.rsplit("/", 1)[-1],
                                 is_spoiler=lambda: spoiler, flags=discord.AttachmentFlags._from_value(flags))


def post(*attachments, nsfw=False, content="the cat filed my taxes", embeds=(), stickers=()):
    return types.SimpleNamespace(content=content, attachments=list(attachments), embeds=list(embeds),
                                 stickers=list(stickers), channel=types.SimpleNamespace(is_nsfw=lambda: nsfw))


def preview(kind, url=None, video=None, image=None, thumbnail=None, flags=0):
    """A link's preview, as Discord adds it to the message"""
    def media(link):
        return types.SimpleNamespace(url=link) if link else None
    return types.SimpleNamespace(type=kind, url=url, video=media(video), image=media(image),
                                 thumbnail=media(thumbnail), flags=types.SimpleNamespace(value=flags))


def sticker(url, sticker_format=discord.StickerFormatType.png):
    return types.SimpleNamespace(url=url, format=sticker_format, name="cat")


GIF_LINK = "https://tenor.com/view/cat-dance-123"
GIF_PREVIEW = preview("gifv", url=GIF_LINK, video="https://media.tenor.com/abcAAAPo/cat-dance.mp4")
GIF = "https://media.tenor.com/abcAAAAC/cat-dance.gif"
LINKED_VIDEO = "https://videos.example/cat.mp4"
VIDEO_FILE_PREVIEW = preview("video", url=LINKED_VIDEO, video=LINKED_VIDEO)
STICKER = "https://media.discordapp.net/stickers/1.png"


PICTURE = "https://cdn.example/cat.png"
VIDEO = "https://cdn.example/cat.mp4"

# What the post holds, and the media both Wrapped show as (link, behind a spoiler)
SHOWN = {
    "a picture": (post(attachment(PICTURE, "image/png")), (PICTURE, False)),
    "a video": (post(attachment(VIDEO, "video/mp4")), (VIDEO, False)),
    "a video known only by its name": (post(attachment("https://cdn.example/cat.mov")),
                                       ("https://cdn.example/cat.mov", False)),
    "a picture behind a spoiler": (post(attachment(PICTURE, "image/png", spoiler=True)), (PICTURE, True)),
    "a video behind a spoiler": (post(attachment(VIDEO, "video/mp4", spoiler=True)), (VIDEO, True)),
    "a file, then a video": (post(attachment("https://cdn.example/notes.pdf", "application/pdf"),
                                  attachment(VIDEO, "video/mp4")), (VIDEO, False)),
    "a GIF link": (post(content=GIF_LINK, embeds=[GIF_PREVIEW]), (GIF, False)),
    "a GIF link with words": (post(content=f"me on friday {GIF_LINK}", embeds=[GIF_PREVIEW]), (GIF, False)),
    "a GIF link behind a spoiler": (post(content=f"||{GIF_LINK}||", embeds=[GIF_PREVIEW]), (GIF, True)),
    "a picture link behind a spoiler": (post(content="||https://pics.example/cat.png||",
                                             embeds=[preview("image", url="https://pics.example/cat.png")]),
                                        ("https://pics.example/cat.png", True)),
    "an open GIF link before a spoilered one": (post(content=f"{GIF_LINK} ||https://tenor.com/view/dog-456||", embeds=[
        GIF_PREVIEW, preview("gifv", url="https://tenor.com/view/dog-456",
                             video="https://media.tenor.com/defAAAPo/dog.mp4")]), (GIF, False)),
    "a link straight to a video file behind a spoiler": (post(content=f"||{LINKED_VIDEO}||", embeds=[VIDEO_FILE_PREVIEW]),
                                                         (LINKED_VIDEO, True)),
    "a picture link": (post(content="https://pics.example/cat.png",
                            embeds=[preview("image", url="https://pics.example/cat.png")]),
                       ("https://pics.example/cat.png", False)),
    "a link straight to a video file": (post(content=LINKED_VIDEO, embeds=[VIDEO_FILE_PREVIEW]), (LINKED_VIDEO, False)),
    "a YouTube link, by its picture": (post(content="https://youtu.be/abc", embeds=[preview(
        "video", url="https://youtu.be/abc", video="https://www.youtube.com/embed/abc",
        thumbnail="https://i.ytimg.com/vi/abc/hq.jpg")]), ("https://i.ytimg.com/vi/abc/hq.jpg", False)),
    "a sticker": (post(stickers=[sticker(STICKER)]), (STICKER, False)),
    "an attachment before a link's preview": (post(attachment(PICTURE, "image/png"), content=GIF_LINK,
                                                   embeds=[GIF_PREVIEW]), (PICTURE, False)),
}
NOT_SHOWN = {
    "no attachment": post(),
    "only a file": post(attachment("https://cdn.example/notes.pdf", "application/pdf")),
    "a picture Discord flagged": post(attachment(PICTURE, "image/png", flags=board_post.EXPLICIT_CONTENT)),
    "a video Discord flagged": post(attachment(VIDEO, "video/mp4", flags=board_post.GORE_CONTENT)),
    "a picture from an age-restricted channel": post(attachment(PICTURE, "image/png"), nsfw=True),
    "a video from an age-restricted channel": post(attachment(VIDEO, "video/mp4"), nsfw=True),
    "a link Discord shows no preview for": post(content="https://example.com/page"),
    "a GIF link Discord flagged": post(content=GIF_LINK, embeds=[preview(
        "gifv", url=GIF_LINK, video="https://media.tenor.com/abcAAAPo/cat-dance.mp4",
        flags=board_post.EXPLICIT_CONTENT)]),
    "a GIF link from an age-restricted channel": post(content=GIF_LINK, embeds=[GIF_PREVIEW], nsfw=True),
    "an animated sticker no gallery can show": post(stickers=[sticker(
        "https://media.discordapp.net/stickers/2.json", discord.StickerFormatType.lottie)]),
}


def shown_media(view) -> list[tuple[str, bool]]:
    """Every picture and video a card shows, in its galleries and beside its sections, with its spoiler"""
    shown = []
    for child in view.walk_children():
        if isinstance(child, discord.ui.MediaGallery):
            shown += [(item.media.url, item.spoiler) for item in child.items]
        elif isinstance(child, discord.ui.Section) and isinstance(child.accessory, discord.ui.Thumbnail):
            shown.append((child.accessory.media.url, child.accessory.spoiler))
    return shown


def galleries(view) -> list[tuple[str, bool]]:
    return [(item.media.url, item.spoiler) for child in view.walk_children()
            if isinstance(child, discord.ui.MediaGallery) for item in child.items]


def personal_card(best_post) -> discord.ui.LayoutView:
    """/hof_wrapped's card, without an avatar, so the only picture it can show is the post's"""
    return wrapped_card.wrapped_view(summary(most_reacted_post_message_id=BEST_POST_ID), "Mia", None, best_post,
                                     walk())


def server_card(best_post) -> discord.ui.LayoutView:
    """The server Wrapped, for a server without an icon, so the only picture it can show is the post's"""
    return hof_wrapped.server_wrapped_view(wrapped_guild(), [server_wrapped_row()], best_post)


class BothWrappedShowTheMediaTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_show_the_posts_picture_or_video(self):
        for case, (best_post, expected) in SHOWN.items():
            for name, card in (("/hof_wrapped", personal_card), ("server Wrapped", server_card)):
                with self.subTest(case, card=name):
                    self.assertEqual([expected], shown_media(card(best_post)))

    async def test_a_video_plays_in_a_gallery_in_both(self):
        """A thumbnail cannot play a video, and an embed cannot hold one at all"""
        for case in ("a video", "a video known only by its name", "a video behind a spoiler",
                     "a link straight to a video file"):
            best_post, expected = SHOWN[case]
            for name, card in (("/hof_wrapped", personal_card), ("server Wrapped", server_card)):
                with self.subTest(case, card=name):
                    self.assertEqual([expected], galleries(card(best_post)))

    async def test_the_server_wrapped_shows_a_picture_full_width(self):
        """/hof_wrapped sets it beside the post's words; the server Wrapped has no section for it to sit in"""
        best_post, expected = SHOWN["a picture"]

        self.assertEqual([expected], galleries(server_card(best_post)))

    async def test_neither_shows_media_that_cannot_or_must_not_be_shown(self):
        for case, best_post in NOT_SHOWN.items():
            for name, card in (("/hof_wrapped", personal_card), ("server Wrapped", server_card)):
                with self.subTest(case, card=name):
                    self.assertEqual([], shown_media(card(best_post)))

    async def test_neither_shows_media_when_the_post_could_not_be_read(self):
        for name, card in (("/hof_wrapped", personal_card), ("server Wrapped", server_card)):
            with self.subTest(card=name):
                self.assertEqual([], shown_media(card(None)))

    async def test_the_server_wrapped_shows_no_media_without_a_most_reacted_post(self):
        best_post, _expected = SHOWN["a video"]
        row = {**server_wrapped_row(), "most_reacted_post_reaction_count": 0}

        self.assertEqual([], shown_media(hof_wrapped.server_wrapped_view(wrapped_guild(), [row], best_post)))


def card_text(view) -> str:
    return "\n".join(child.content for child in view.walk_children() if isinstance(child, discord.ui.TextDisplay))


class LinkQuoteTests(unittest.IsolatedAsyncioTestCase):
    """A message that is only a link shows its preview in place of the link, as Discord and the board show it"""

    async def test_a_bare_gif_link_is_not_quoted_above_its_gif(self):
        best_post, _expected = SHOWN["a GIF link"]
        for name, card in (("/hof_wrapped", personal_card), ("server Wrapped", server_card)):
            with self.subTest(card=name):
                self.assertNotIn(GIF_LINK, card_text(card(best_post)))

    async def test_words_around_a_link_are_still_quoted(self):
        best_post, _expected = SHOWN["a GIF link with words"]
        for name, card in (("/hof_wrapped", personal_card), ("server Wrapped", server_card)):
            with self.subTest(card=name):
                self.assertIn("me on friday", card_text(card(best_post)))

    async def test_a_link_without_a_preview_is_quoted(self):
        best_post = NOT_SHOWN["a link Discord shows no preview for"]
        for name, card in (("/hof_wrapped", personal_card), ("server Wrapped", server_card)):
            with self.subTest(card=name):
                self.assertIn("https://example.com/page", card_text(card(best_post)))


class ServerWrappedCardTests(unittest.IsolatedAsyncioTestCase):
    """The server Wrapped is a card, so it can play a video, and it says everything the embed said"""

    async def test_says_every_part_of_the_server_wrapped(self):
        best_post, _expected = SHOWN["a video"]
        embed = hof_wrapped.create_server_embed(wrapped_guild(), [server_wrapped_row()], best_post)
        text = "\n".join(child.content for child in server_card(best_post).walk_children()
                         if isinstance(child, discord.ui.TextDisplay))

        for part in [embed.title, embed.description, embed.footer.text] + [f"**{field.name}**\n{field.value}"
                                                                         for field in embed.fields]:
            self.assertIn(part, text)

    async def test_the_post_comes_after_its_words_and_before_the_footer(self):
        best_post, _expected = SHOWN["a video"]
        children = [child for child in server_card(best_post).walk_children()
                    if isinstance(child, (discord.ui.TextDisplay, discord.ui.MediaGallery))]
        gallery = next(index for index, child in enumerate(children) if isinstance(child, discord.ui.MediaGallery))

        self.assertIn("Most Reacted HOF Post", children[gallery - 1].content)
        self.assertTrue(children[gallery + 1].content.startswith("-# "))

    async def test_stays_within_discords_text_limit_with_full_lists(self):
        """Five members, fans, channels and emojis with long IDs, and the longest quote the post can have"""
        many = '{' + ", ".join(f'"{10 ** 18 + index}": {50 - index}' for index in range(10)) + '}'
        rows = [{**server_wrapped_row(), "user_id": 10 ** 18 + index, "most_used_channels": many,
                 "most_used_emojis": many, "fan_of_users": many, "users_fans": many} for index in range(10)]
        long_post = post(attachment(VIDEO, "video/mp4"))
        long_post.content = "word " * 2000
        text = "\n".join(child.content for child in
                         hof_wrapped.server_wrapped_view(wrapped_guild(), rows, long_post).walk_children()
                         if isinstance(child, discord.ui.TextDisplay))

        self.assertLessEqual(len(text), 4000)


if __name__ == "__main__":
    unittest.main()
