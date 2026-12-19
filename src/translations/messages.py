# Strings for bot responses
from enums import command_refs

BOT_PERMISSIONS_ERROR = "The bot does not have the required permissions to setup the server"
SERVER_ALREADY_SETUP = "The server is already set up"
CUSTOM_EMOJI_CHECK_DISABLED = (
    "The emoji whitelist is not turned on for this server. Someone with the Manage Server permission can turn "
    f"it on with {command_refs.CUSTOM_EMOJI_CHECK_LOGIC}, or in {command_refs.CONFIG}: press **Change settings** "
    "and tick **Only count whitelisted emojis**."
)
# /invite and /vote answer with link buttons, so the text says why to click and leaves the URL to the button
VOTE_MESSAGE = "Votes on top.gg help more servers find Hall of Fame. You can vote every 12 hours."
# The permissions the bot uses, asked for up front since granting them after the install does not
# work: View Channel, Send Messages, Read Message History, Embed Links, Use External Emojis (the
# leaderboard emojis), Manage Messages (chat in the board channel), Manage Channels and Manage Roles
# (creating the board channel and setting its overwrites), Send Messages in Threads (answering a ping
# inside a thread), Attach Files (the counting methods picture /calculation_method answers with). Add
# Reactions is not used yet, but is asked for now so later features work on servers that install today.
# tests/test_commands.py checks the value.
INVITE_PERMISSIONS = 275146730576
# integration_type=0 installs to a server, so the link keeps working if user installs are added
INVITE_URL = ("https://discord.com/oauth2/authorize?client_id=1177041673352663070"
              f"&permissions={INVITE_PERMISSIONS}&integration_type=0&scope=bot+applications.commands")
# integration_type=1 adds the bot to a member's own account, which offers the commands that need no server
# set up (see USER_INSTALL in main.py) in DMs and in servers without Hall of Fame
USER_INSTALL_URL = ("https://discord.com/oauth2/authorize?client_id=1177041673352663070"
                    "&integration_type=1&scope=applications.commands")
VOTE_URL = "https://top.gg/bot/1177041673352663070/vote"
# The bot's page on top.gg, where its reviews are written
REVIEW_URL = "https://top.gg/bot/1177041673352663070"
SUPPORT_SERVER_URL = "https://discord.gg/r98WC5GHcn"
SOURCE_URL = "https://github.com/LukasKristensen/discord-hall-of-fame-bot"
INVITE_BUTTON = "Add to a server"
USER_INSTALL_BUTTON = "Add to your account"
VOTE_BUTTON = "Vote on top.gg"
REVIEW_BUTTON = "Leave a review"
# Wrapped is when members are most pleased with the bot, so both Wrapped posts ask for a review. Only an ask:
# top.gg allows nothing in return for one
REVIEW_ASK = ("Hall of Fame is free, and built and run as a hobby. Enjoying it? "
              f"[A review on top.gg]({REVIEW_URL}) helps other servers find it.")
WRAPPED_REVIEW_ASK = f"-# {REVIEW_ASK}"
SUPPORT_SERVER_BUTTON = "Support server"
# Footer on every Hall of Fame post: the brand only, since the board is the server's showcase and an ask on
# every post would read as an ad. The ask goes on replies a member asked for instead
POST_FOOTER = "Hall of Fame"
# Components V2 posts
POST_JUMP = "Jump to message"
POST_REPLYING_TO = "Replying to **{name}**"
POST_IN_CHANNEL = "in {channel}"
POST_COUNTED = "{count} counted toward the " + POST_FOOTER
POST_MORE_EMOJIS = "+{count}"
POST_MORE_IN_ORIGINAL = "{count} more in the original message"
POST_REPLYING_TO_DELETED = "Replying to a deleted message"
POST_FORWARDED = "Forwarded"
POST_FORWARD_NOT_SHOWN = "The forwarded message is not shown"
POST_STICKER = "Sticker: {name}"
# What a quoted reply holds when it has no words, as Discord's reply preview names it
POST_QUOTE_IMAGE = "Image"
POST_QUOTE_VIDEO = "Video"
POST_QUOTE_GIF = "GIF"
POST_QUOTE_FILE = "File: {name}"
POST_QUOTE_POLL = "Poll: {question}"
POST_VOICE_MESSAGE = "Voice message"
POST_POLL = "Poll"
POST_POLL_VOTE = "{count} vote"
POST_POLL_VOTES = "{count} votes"
# Footers render plain text only, so the command is named rather than a clickable command_refs mention
INVITE_FOOTER = "Run a server? Add Hall of Fame with /invite"
# The server Wrapped, which lands on every board in the same few days of December. It is the one post a
# year every member reads, so it carries the brand and the ask together
SERVER_WRAPPED_FOOTER = "Hall of Fame Wrapped · Run a server? Add it with /invite"
# /user_profile and /leaderboard, whose figures come from the daily task
STATS_FOOTER = f"Updated every 24 hours · {INVITE_FOOTER}"
PATCH_NOTES_URL = "https://discord.gg/GmFtfySetp"
# The bot's App Directory page. Opens its profile with an Add App button, and is a third the length of
# INVITE_URL, which reads as noise wherever the raw link is shown
APP_DIRECTORY_URL = "https://discord.com/discovery/applications/1177041673352663070"
# Topic of the board channel, shown to everyone who opens it. The install link goes first, since the
# channel header only shows the start of a long topic
HOF_CHANNEL_TOPIC = (f"The best moments of this server, picked by your reactions. Add Hall of Fame to your own "
                     f"server: {APP_DIRECTORY_URL} · Patch notes: {PATCH_NOTES_URL}")
# Topics the bot set itself in earlier versions, written out in full rather than built from the
# constants above, so a later change to those cannot hide an old topic. A board whose topic is still
# one of these is moved to HOF_CHANNEL_TOPIC, while a topic an admin wrote is never touched
LEGACY_HOF_CHANNEL_TOPICS = (
    "Patch notes for Hall Of Fame: https://discord.gg/GmFtfySetp",
    "The best moments of this server, picked by your reactions. Want one in your own server? Add Hall of Fame: "
    "https://discord.com/oauth2/authorize?client_id=1177041673352663070&permissions=275146730576"
    "&integration_type=0&scope=bot+applications.commands · Patch notes: https://discord.gg/GmFtfySetp",
)
INVITE_MESSAGE = ("Add Hall of Fame to a server you run, or to your account to see your own profile and data "
                  "anywhere, DMs included. Need a hand setting it up? Ask in the support server.")
NOT_AUTHORIZED = "This command is only for members with the Manage Server permission."
DEV_NOT_AUTHORIZED = "You are not authorized to use this command, only for developers"
WHITELIST_CLEARED = "✅ Whitelist cleared. Every emoji counts toward the threshold again until one is added with {command}."
WHITELIST_ALREADY_EMPTY = "ℹ️ The whitelist is already empty."
WHITELIST_ADDED = "✅ {emoji} added to the whitelist ({count} in total)."
WHITELIST_ADDED_SEVERAL = "✅ Added to the whitelist: {emojis} ({count} in total)."
WHITELIST_ALREADY_EXISTS = "ℹ️ {emoji} is already in the whitelist."
WHITELIST_ALREADY_LISTED = "ℹ️ Already in the whitelist: {emojis}"
WHITELIST_NOTHING_GIVEN = "No emoji was given."
WHITELIST_FULL_SKIPPED = ("Not added, as the whitelist is full at {limit} emojis: {emojis}. "
                          "Remove one with {command} first.")
# Reactions are matched on the emoji itself, so anything else would never count
WHITELIST_NOT_AN_EMOJI = ("❌ Not an emoji: {typed}. Pick the emoji from the emoji picker so Discord sends the emoji "
                          "itself. Several can be added at once, such as 🔥 ⭐ 💀.")
# A typed :name: arrives as text, which matches no reaction, unless it names a custom emoji of the server
WHITELIST_UNKNOWN_SHORTCODE = "❌ Not an emoji the bot recognises: {typed}. Pick it from the emoji picker instead."
WHITELIST_DEAD_ENTRIES = ("⚠️ Never matches a reaction, so it is not counted: {entries}. Remove it with {remove} and "
                          "add the emoji again with {add}, picked from the emoji picker.")
WHITELIST_REMOVED = "✅ {emoji} removed from the whitelist ({count} left)."
WHITELIST_NOT_FOUND = "{emoji} is not in the whitelist. See the current list with {command}."
WHITELIST_EMPTY_NOTE = "\nThe whitelist is empty, so every emoji counts until one is added with {command}."
FAILED_SETUP_HOF = ("Failed to setup Hall Of Fame for server {serverName}.\n"
                    "This may be due to missing permissions, try re-inviting the bot with the correct permissions.\n"
                    f"If the problem persists, please contact support. {SUPPORT_SERVER_URL}\n"
                    f"Want to setup the Hall Of Fame manually? Someone with the Manage Server permission can use "
                    f"{command_refs.SET_HALL_OF_FAME_CHANNEL}.")
ERROR_SERVER_NOT_SETUP = ("The bot is not set up yet because the installation failed, often due to missing "
                          f"permissions. Use {command_refs.SET_HALL_OF_FAME_CHANNEL} to complete the installation "
                          f"manually, then run {command_refs.TROUBLESHOOT} to confirm everything is in place.")
BOT_LOADING = "Please wait while the bot is loading..."
COMMAND_ON_COOLDOWN = "This command is on a daily cooldown. Please try again later."
FEEDBACK_ON_COOLDOWN = ("You have sent {limit} pieces of feedback today, the most allowed in a day. Try again "
                        f"tomorrow, or ask in the support server: <{SUPPORT_SERVER_URL}>")
# /feedback. The topic is a choice on the command itself, since it shapes the form before it opens: its title,
# and what its two text fields ask for
FEEDBACK_TOPICS = {
    "bug": "Bug report",
    "idea": "Idea or feature request",
    "question": "Question",
    "other": "Something else",
}
# Per topic: the form's title, then the label and placeholder of the short field and of the long one. Discord
# allows 45 characters for a title or label and 100 for a placeholder, which the feedback tests check
FEEDBACK_FORMS = {
    "bug": ("Report a bug",
            "What went wrong?", "For example: a popular message was not posted",
            "Details", "What you did, what happened instead, and which command or message it was"),
    "idea": ("Suggest an idea",
             "Your idea in a few words", "For example: a monthly champion post on the board",
             "Details", "What it should do, and how it would help your server"),
    "question": ("Ask a question",
                 "Your question", "For example: how is the reaction count worked out?",
                 "Details", "Anything that helps answer it, such as the command you used"),
    "other": ("Send feedback",
              "Title", "What it is about, in a few words",
              "Message", "Your feedback"),
}
# Private, since a thank-you is of no use to the rest of the channel
FEEDBACK_SENT = "✅ Thanks, your feedback reached the developer."
# The optional field every feedback form ends with. Discord allows 45 characters for a label, which the
# feedback tests check
FEEDBACK_CONTACT_LABEL = "The developer may message me about this"
SETTING_CHANGED = "✅ {label}: **{value}**"
SETTING_UNCHANGED = "ℹ️ {label} is already **{value}**, so nothing changed."
REACTION_THRESHOLD_NOTE = ("A message reaches the Hall of Fame once it has {threshold} reaction{plural}, "
                           "counted as: {method}.")
# The counting methods picture on GitHub, shown as an embed image when /calculation_method's answer cannot
# attach it. The raw file rather than the page around it, so Discord renders the image itself
COUNTING_METHODS_PICTURE_URL = ("https://raw.githubusercontent.com/LukasKristensen/discord-hall-of-fame-bot/main/"
                                "Assets/reaction_calculation_methods_wide.jpg")
POST_DUE_DATE_NOTE = "Messages older than {days} day{plural} can no longer reach the Hall of Fame."
HOF_CHANNEL_SET = "✅ Hall of Fame channel set to {channel}."
HOF_CHANNEL_SET_ANNOUNCEMENT_FAILED = ("✅ Hall of Fame channel set to {channel}, but the bot could not post its "
                                       "announcement there. Check that it can send messages in the channel.")
# The Why isn't this on the board? message command. Discord shows it under Apps when a message is
# right-clicked or long-pressed, and allows at most 32 characters
WHY_MENU_NAME = "Why isn't this on the board?"
# Tells members on the board itself how to ask about their own message, since they are the ones who wonder
WHY_HINT = (f"❓ **Wondering why a message didn't make it?** Right-click or long-press it, then "
            f"Apps > **{WHY_MENU_NAME}**")
# The button that runs /troubleshoot, under the welcome message, /config and the note posted on join
TROUBLESHOOT_BUTTON = "Troubleshoot"
# Closes /config, which is most often looked up because something is not working
CONFIG_TROUBLESHOOT_HINT = (f"Something not working? Press **{TROUBLESHOOT_BUTTON}** below, or ask about one message "
                            f"with Apps > **{WHY_MENU_NAME}**")
# The one form for a board's settings, opened by a button under /config, /troubleshoot and the welcome message.
# Discord allows 45 characters for a form title, a label or an option, and 100 for a description, which the
# settings form tests check
SETTINGS_BUTTON = "Change settings"
SETTINGS_SET_UP_BUTTON = "Set up"
SETTINGS_FORM_TITLE = "Hall of Fame settings"
SETTINGS_CHANNEL_LABEL = "Board channel"
SETTINGS_CHANNEL_DESCRIPTION = "Where Hall of Fame posts go"
SETTINGS_THRESHOLD_LABEL = "Reaction threshold"
SETTINGS_THRESHOLD_DESCRIPTION = "How many reactions a message needs, {minimum} to {maximum}"
SETTINGS_DUE_DATE_LABEL = "Oldest message that can qualify"
SETTINGS_DUE_DATE_DESCRIPTION = "In days, {minimum} to {maximum}"
SETTINGS_METHOD_LABEL = "How reactions are counted"
# Per counting method: the option and what it means
SETTINGS_METHOD_OPTIONS = {
    "most_reactions_on_emoji": ("Most reactions on one emoji", "Recommended. One reaction should carry a message"),
    "total_reactions": ("Total reactions", "Every emoji added together"),
    "unique_users": ("How many members reacted", "Each member counts once"),
}
SETTINGS_RULES_LABEL = "Rules"
SETTINGS_RULES_DESCRIPTION = "Ticked rules are on. Add emojis to the whitelist with its own commands"
# The on/off settings: the box in the form, then how the answer names it, the same as the setting's own command
SETTING_AUTHOR_REACTION = "Author's own reaction counts toward the threshold"
SETTING_REQUIRE_MEDIA = "Only posts with an image or video can reach the Hall of Fame"
SETTING_HIDE_BELOW_THRESHOLD = "Hide Hall of Fame posts that drop below the threshold"
SETTING_IGNORE_BOTS = "Ignore messages from bots"
SETTING_CHAT_IN_BOARD = "Members can chat in the Hall of Fame channel"
SETTING_GLOBAL_PROFILES = "Posts here count toward members' totals across servers"
SETTING_WHITELIST_ONLY = "Only whitelisted emojis count toward the threshold"
SETTINGS_RULE_OPTIONS = {
    "include_author_in_reaction_calculation": ("Count the author's own reaction", SETTING_AUTHOR_REACTION),
    "require_image_or_video": ("Only messages with an image or video", SETTING_REQUIRE_MEDIA),
    "hide_hof_post_below_threshold": ("Hide posts that drop below the threshold", SETTING_HIDE_BELOW_THRESHOLD),
    "ignore_bot_messages": ("Leave out messages from other bots", SETTING_IGNORE_BOTS),
    "allow_messages_in_hof_channel": ("Allow chat in the board channel", SETTING_CHAT_IN_BOARD),
    "count_in_global_profiles": ("Count toward members' totals across servers", SETTING_GLOBAL_PROFILES),
    "custom_emoji_check_logic": ("Only count whitelisted emojis", SETTING_WHITELIST_ONLY),
}
WHITELIST_ON_NOTE = (f"Manage the list with {command_refs.WHITELIST_EMOJI}, {command_refs.UNWHITELIST_EMOJI} "
                     f"and {command_refs.CLEAR_WHITELIST}.")
CONFIG_MOVED_NOTE = f"-# This command is being renamed to {command_refs.CONFIG}, which shows the same settings."
CHAT_IN_BOARD_OFF_NOTE = "Messages members post in the Hall of Fame channel will be removed."
HIDE_BELOW_THRESHOLD_ON_NOTE = "They show again once they are back above it."
# The answer to the form, only for the admin who sent it
SETTINGS_SAVED = "✅ Settings saved:"
SETTINGS_CHANGED_LINE = "• {label}: **{value}**"
SETTINGS_NOTHING_CHANGED = "ℹ️ Nothing changed, every setting already had the value you sent."
SETTINGS_NOT_A_NUMBER = "{label} must be a whole number from {minimum} to {maximum}, but got \"{value}\"."
SETTINGS_NOT_SAVED = "Nothing was saved. Press the button again to fix it."
SETTINGS_ANNOUNCEMENT_FAILED = ("The bot could not post its announcement in {channel}. Check that it can send "
                                "messages there.")
# The first message in a board the bot created when it joined
HOF_WELCOME = ("🎉 **Welcome to the Hall of Fame!** 🎉\n"
               "When a message receives **{threshold} or more (default threshold) of the same reaction**, it’s "
               "automatically **reposted here** to celebrate its popularity.\n\n"
               "🔧 **Customize your setup** (needs the Manage Server permission)**:**\n"
               f"   • Press **{SETTINGS_SET_UP_BUTTON}** below to change every setting in one form: the threshold, "
               "how reactions are counted (e.g. all votes on a message, not just the highest reaction) and more\n"
               f"   • See and change your settings any time with {command_refs.CONFIG}\n"
               f"   • Or change one at a time, such as the threshold with {command_refs.SET_REACTION_THRESHOLD} or "
               f"the counting with {command_refs.CALCULATION_METHOD} (every command is in {command_refs.HELP})\n\n"
               "✨ **Want to only track specific emojis?**\n"
               "   Tick **Only count whitelisted emojis** in the form or use "
               f"{command_refs.CUSTOM_EMOJI_CHECK_LOGIC}, then add them with {command_refs.WHITELIST_EMOJI}\n\n"
               "🛡️ **Note on channel permissions:**\n"
               "   If most of your channels are view-blocked behind a certain role, the bot will not be able to see "
               "messages from these channels unless given that role.\n\n"
               f"{WHY_HINT}\n\n"
               "💬 **Questions or ideas?** Ask in the support server.\n")
# Posted in the channel the board moved to. A brand-new setup posts its own welcome instead
HOF_CHANNEL_MOVED_ANNOUNCEMENT = ("🏆 **This is now the Hall of Fame channel!** 🏆\n"
                                  "{user} moved the Hall of Fame here. Messages that reach **{threshold}** reactions "
                                  "will be reposted in this channel from now on.\n"
                                  "Change the threshold with {threshold_command}, or it and every other setting "
                                  "with {config_command}.\n"
                                  f"{WHY_HINT}")
HOF_CHANNEL_UNCHANGED ="ℹ️ {channel} is already the Hall of Fame channel."
HOF_CHANNEL_MISSING_PERMISSIONS = ("Could not use {channel} as the Hall of Fame channel. The bot is missing these "
                                   "permissions there: ``{missing_permissions}``\n"
                                   "Grant them in the channel settings, then try again.")
HOF_CHANNEL_SETUP_FAILED = ("Could not set up the Hall of Fame in {channel}. Check that the bot can see and post "
                            "in it, then try again. If it keeps failing, ask in the support server: "
                            f"<{SUPPORT_SERVER_URL}>")
PROFILE_BOT_USER = "Bots do not have a Hall of Fame profile."
COMMAND_NOT_IN_CLOSED_BOARD = "{channel} is kept for Hall of Fame posts only, so use this command in another channel."

# The section at the bottom of /user_profile with a member's totals across every server. Totals only:
# no server name, server ID or message content is ever shown
GLOBAL_PROFILE_HEADING = "🌍 Every server"
# The highlights under the profile columns. Each line is left out when there is nothing for it
HIGHLIGHTS_HEADING = "✨ Highlights"
HIGHLIGHT_BEST_POST = "🔥 Best post: {reactions} · [Jump to it]({url})"
HIGHLIGHT_LAST_FEATURED = "📅 Last featured {timestamp}"
HIGHLIGHT_BEHIND = "🎯 {posts} behind #{rank} {period}"
HIGHLIGHT_LEVEL_WITH = "🎯 Level with #{rank} {period}"
HIGHLIGHT_LEADING = "🎯 Leading {period} by {posts}"
HIGHLIGHT_SHARING_FIRST = "🎯 Sharing first place {period}"
# The badges field on /user_profile, one line of the badges a member has earned. A badge about other
# servers says how many, never which
BADGES_HEADING = "🏅 Badges"
BADGE_MONTHLY_CHAMPION = "🥇 Monthly champion"
BADGE_POSTS = "📈 {posts} posts"
BADGE_STREAK = "🔥 {months} months in a row"
BADGE_VETERAN = "🎂 Featured for a year"
BADGE_BIG_POST = "💯 100-reaction post"
BADGE_BIG_MONTH = "📅 10 posts in one month"
BADGE_SERVERS = "🌐 Featured in {servers} servers"
# Replaces STATS_FOOTER when the every-server column is shown, so the card carries one ask, not two
GLOBAL_STATS_FOOTER = "Updated every 24 hours · Only servers with Hall of Fame count · Add it to yours with /invite"
GLOBAL_PROFILE_COUNTING_ON_NOTE = ("Members' totals across servers include their posts from this server. The server itself "
                                   "is never named.")
GLOBAL_PROFILE_COUNTING_OFF_NOTE = ("Posts from this server no longer count toward anyone's totals across servers. Profiles "
                                    "inside this server are unchanged.")

# /my_data and its buttons, answered privately to the member who asked
PRIVACY_POLICY_URL = f"{SOURCE_URL}/blob/main/PRIVACY.md"
MY_DATA_STORED = ("📦 Hall of Fame stores {posts} featured post{posts_plural}, your standing in {servers} "
                  "server{servers_plural} and {wrapped} Wrapped entr{wrapped_plural} about you.")
# Also shown right after a deletion, when posts of the member's are still on boards, so it must not say
# that nothing of theirs was ever featured. It names what is not stored rather than saying nothing is,
# since a member's choices, such as not being featured, are stored and listed below it
MY_DATA_NOTHING_STORED = "📦 No posts, server standings or Wrapped entries are stored about you."
# When not even a choice is stored, so the panel says why Download and Delete are greyed out
MY_DATA_NOTHING_AT_ALL = "📦 Hall of Fame stores nothing about you, so there is nothing to download or delete."
MY_DATA_TOTALS_SHOWN = "🌍 Your totals across servers are shown on your profile."
MY_DATA_TOTALS_SHOWN_ONCE_FEATURED = "🌍 Once you are featured, your totals across servers are shown on your profile."
MY_DATA_TOTALS_HIDDEN = ("🔒 Your totals across servers are hidden, so your profile shows only the numbers from the "
                         "server it is looked up in. Hall of Fame keeps your user ID and the date you hid them "
                         "({since}) to remember this.")
MY_DATA_NOT_FEATURED = ("🚫 New messages of yours are not featured: since you asked ({since}), they are not "
                        "reposted to any board or stored. Hall of Fame keeps your user ID and that date, because "
                        "otherwise it would have no way to know to skip your messages.")
MY_DATA_EARLIER_KEPT = "Your earlier posts and statistics are kept until you delete them with **Delete my data**."
MY_DATA_DELETED = ("🗑️ You deleted your data ({since}). Hall of Fame keeps your user ID and that date until the "
                   "end of {until}, so Hall of Fame Wrapped does not build you again from your reactions.")
MY_DATA_FOOTER = ("Message text, images and your username are never stored. "
                  "Privacy policy: <" + PRIVACY_POLICY_URL + ">")
MY_DATA_DOWNLOAD_BUTTON = "Download my data"
HIDE_TOTALS_BUTTON = "Hide my totals across servers"
SHOW_TOTALS_BUTTON = "Show my totals across servers"
MY_DATA_EXPORT = "Everything Hall of Fame stores about you is in the attached file."
MY_DATA_EXPORT_PARTS = ("Everything Hall of Fame stores about you is in the attached files. It was too big for one "
                        "file, so it is split into {parts} parts. Each part is a complete JSON file, and together "
                        "they hold every row once.")
MY_DATA_EXPORT_TOO_LARGE = ("Your data is too big to send through Discord. Ask for it in the support server and we "
                            f"will send it another way: <{SUPPORT_SERVER_URL}>")
MY_DATA_EXPORT_SEND_FAILED = ("Discord did not accept the file with your data, so it was not fully sent. Please try "
                              "again in a moment. If it keeps happening, ask in the support server: "
                              f"<{SUPPORT_SERVER_URL}>")
MY_DATA_DOWNLOAD_ON_COOLDOWN = "You already downloaded your data today. You can download it again tomorrow."
MY_DATA_DELETE_ON_COOLDOWN = "You already deleted your data today. You can delete it again tomorrow."
MY_DATA_NOT_YOURS = "Only the member who ran this command can use these buttons."
DELETE_MY_DATA_CONFIRM = ("Here is what happens when you delete your data. You are taken off every member "
                          "leaderboard, profile and Wrapped, in every server, and this cannot be undone. Your posts "
                          "stay on the boards, since they belong to those servers, but they are no longer credited to "
                          "you. If you hid your totals across servers, that choice is deleted too.")
# Added to the confirmation for a member who asked not to be featured, since deleting everything includes
# the record that keeps their messages off the boards
DELETE_MY_DATA_CONFIRM_OPT_OUT = ("You asked not to be featured, and that choice is deleted too, so new messages of "
                                  "yours can be featured again. You can stop that again right after deleting.")
DELETE_MY_DATA_BUTTON = "Delete my data"
STOP_FEATURING_BUTTON = "Stop featuring me"
FEATURE_ME_AGAIN_BUTTON = "Feature me again"
STOPPED_FEATURING = "✅ New messages of yours are not featured from now on."
DELETE_MY_DATA_DONE_STOPPED = ("✅ New messages of yours are not featured from now on: the bot does not repost or "
                               "store them. Run {command} and press **Feature me again** to change your mind.")
COUNTED_AGAIN = "✅ Your messages can be featured again from now on."
CANCEL_BUTTON = "Cancel"
# Ends with the offer to stop being featured, the same as the button on /my_data, since a member who just
# deleted their data is the likeliest to want it
DELETE_MY_DATA_DONE = ("✅ Your data is deleted. You are no longer on any leaderboard, profile or Wrapped. To have "
                       "a repost removed from a board, ask that server's admins.\n\n"
                       "New messages of yours that reach a Hall of Fame are featured and stored as usual. If you "
                       "would rather the bot skip them from now on, press **Stop featuring me**. It keeps just your "
                       "user ID and the date, because otherwise the bot would have no way to know it should skip "
                       "your messages. Change your mind any time with **Feature me again** on {command}.")
DELETE_MY_DATA_CANCELLED = "Nothing was deleted."
DELETE_MY_DATA_EXPIRED = "This confirmation expired and nothing was deleted. Run {command} again to delete your data."
# Sent for any command that fails in a way nothing more specific covers, so it must not assume the
# command was changing a setting
COMMAND_FAILED = ("Something went wrong while running this command. Please try again in a moment. If it keeps "
                  f"happening, let us know in the support server: <{SUPPORT_SERVER_URL}>")
# Sent when Discord asked the bot to wait longer than it will before a request it needed. Nothing is
# wrong with the command or the server, so it says to try again rather than to report it
COMMAND_RATE_LIMITED = ("Discord is limiting how fast Hall of Fame can act right now, so this could not finish. "
                        "Please try again in a minute or two.")
GUILD_ONLY = "This command only works inside a server."
LEADERBOARD_NO_DATA = "The leaderboard is currently empty. Data updates every 24 hours, so please check back later."
PROFILE_NO_DATA = "No profile data is available for this user yet. Data is refreshed every 24 hours."
# /user_profile through a user install, in a DM or a server without Hall of Fame. There is no server to rank
# the member in, so the card has their totals across servers alone, and only for the member who asked
PROFILE_EVERY_SERVER_DESCRIPTION = ("Your totals across every server with Hall of Fame. Use {command} in one of "
                                    "them to see your standing there too.")
PROFILE_OTHERS_OUTSIDE_SERVER = ("Outside a server with Hall of Fame you can only look up your own profile. "
                                 "Run {command} without a member to see yours.")
PROFILE_NOTHING_OUTSIDE_SERVER = ("You have no Hall of Fame posts yet in any server with Hall of Fame. "
                                  "Totals update every 24 hours.")
PROFILE_HIDDEN_OUTSIDE_SERVER_SELF = ("Your totals across servers are hidden, so there is nothing to show outside "
                                      "a server with Hall of Fame. Show them again from {command}.")
MISSING_HOF_CHANNEL_PERMISSIONS = ("The bot is missing the required permissions to post in {channel}.\n"
                                   "Update the channel permission for the bot to have: ``{missing_permissions}``\n"
                                   "If the hall of channel does not exist, someone with the Manage Server permission "
                                   f"can set it up using {command_refs.SET_HALL_OF_FAME_CHANNEL} "
                                   "and ensure the bot has the required permissions.")
MISSING_HOF_CHANNEL_PERMISSIONS_LAST_WARNING = ("This is the last reminder about these permissions. Someone with "
                                                f"the Manage Server permission can run {command_refs.TROUBLESHOOT} "
                                                "any time to check the setup.")
FAILED_TO_FIND_HOF_CHANNEL = (
    "Failed to find the Hall of Fame channel - Ensure the bot has access with "
    "``View Channel, Send Messages, and Read Message History`` permissions.\n"
    f"Someone with the Manage Server permission can set it up using {command_refs.SET_HALL_OF_FAME_CHANNEL} "
    "if it doesn't exist.\n"
    f"For further assistance, contact support: <{SUPPORT_SERVER_URL}>"
)

# The bot's status, shown in turn. Command mentions do not render in a status, so commands are plain
# text, and each stays within the 128 characters Discord shows
PRESENCE_MEMBER_COUNT = "🏆 Hall of Fame - {members:,} users"
PRESENCE_STATUSES = [
    "➕ /invite to add Hall of Fame to your server",
    "📊 /leaderboard - who rules your server?",
]
# Joins the statuses only in Wrapped season, December and January
PRESENCE_WRAPPED = "✨ /hof_wrapped - your year on the board"
# Joins the statuses in November, the month before Wrapped, so members still have time to make the board
PRESENCE_WRAPPED_TEASER = "⏳ Hall of Fame Wrapped is coming - one more month to make the board"

# /hof_wrapped and /server_hof_wrapped when there is no Wrapped to show, answered privately. Wrapped is made
# once a year in December, for servers with a message on their board and for every member credited with one
WRAPPED_NONE_FOR_SERVER = ("**This server has no Hall of Fame Wrapped {year}.** Wrapped is made each December for "
                           "servers with at least one message on their board. Wrapped {next_year} arrives in "
                           "December {next_year}.")
WRAPPED_NONE_FOR_MEMBER = ("**You are not in this server's Hall of Fame Wrapped {year}**, because you had no message "
                           "on its board and had reacted to none of its {year} posts when it was made. Wrapped "
                           "{next_year} arrives in December {next_year} and includes every member with a message on "
                           "the board or a reaction on one of that year's posts.")
# When WRAPPED_YEAR is moved on before its December, no server can have that Wrapped yet
WRAPPED_NOT_OUT_YET = ("**Hall of Fame Wrapped {year} is not out yet.** It arrives in December {year} for every "
                       "server with at least one message on its board.")
# Wrapped leaves out members who asked not to be featured, so promising them the next one would not be true
WRAPPED_NONE_OPTED_OUT = ("**You asked not to be featured**, so no Hall of Fame Wrapped is made for you. You can "
                          "change that with {command}.")

# The /hof_wrapped card and the two cards it opens
WRAPPED_JUMP = "Jump to it"
WRAPPED_SQUARES_BUTTON = "Year in squares"
WRAPPED_TOP_BUTTON = "Top 10"
WRAPPED_MINE_BUTTON = "Get my Wrapped"
# The card is a star on the Hall of Fame walk: the member's name set in it, headline numbers below
WRAPPED_WALK_KICKER = "-# HALL OF FAME WALK · {year}"
WRAPPED_WALK_KICKER_RANKED = "-# HALL OF FAME WALK · STAR #{rank} OF {members} · {year}"
WRAPPED_WALK_STAR_LAID = "star laid {date}"
WRAPPED_WALK_YEAR_ON_WALK = "{ordinal} year on the walk"
WRAPPED_WALK_ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth",
                         "tenth")
# The fame rate as a heading, with bars comparing it with the server's
WRAPPED_FAME_HEADING = "## {fame}"
WRAPPED_FAME_MESSAGES = "-# of {name}'s {messages} messages reached the board"
WRAPPED_FAME_MEMBER = "`{bar}` **{fame}** {name}"
WRAPPED_FAME_SERVER = "`{bar}` {fame} server"
WRAPPED_FAME_TIMES = "-# {times} times the server's rate"
# The other headline numbers, as chips: the value in inline code, then its label
WRAPPED_NUMBERS_HEADING = "### The year in numbers"
WRAPPED_TILE_POSTS = "posts featured"
WRAPPED_TILE_RECEIVED = "reactions received"
WRAPPED_TILE_GIVEN = "reactions given"
WRAPPED_TILE_SHARE = "of the server's featured posts"
WRAPPED_TILE_TO_BOARD = "typical time to get featured"
WRAPPED_TILE_RANKS = "ranks since last year"
# What the chips are compared with, in a small line under them
WRAPPED_NOTE_MORE_POSTS = "{count} more {posts} than {year}"
WRAPPED_NOTE_FEWER_POSTS = "{count} fewer {posts} than {year}"
WRAPPED_NOTE_SAME_POSTS = "as many posts as {year}"
WRAPPED_NOTE_RANKS_UP = "up {count} {ranks} since {year}"
WRAPPED_NOTE_RANKS_DOWN = "down {count} {ranks} since {year}"
WRAPPED_NOTE_SAME_RANK = "same rank as {year}"
# A bar in inline code, then the count and who it is
WRAPPED_BAR_LINE = "`{bar}` {count} {member}"
# A month's posts in the chart of the year, one chip; the space before the count is a no-break space, so it stays
WRAPPED_MONTH_CELL = "`{month} {bar} {count}`"
WRAPPED_WALK_FANS = "### Biggest fans"
WRAPPED_WALK_FANS_NOTE = "-# who reacted most to {name}'s posts"
WRAPPED_WALK_LOYAL = "-# {count} reacted to 3 or more of {name}'s posts"
WRAPPED_WALK_FAN_OF = "### {name}'s favourites"
WRAPPED_WALK_FAN_OF_NOTE = "-# whose posts {name} reacted to most"
WRAPPED_WALK_CO_STAR = "-# {member} is a mutual fan: {received} {reactions} to {name}, {given} back"
WRAPPED_WALK_CHANNELS = "**Neighbourhoods ({count})** · {channels}"
WRAPPED_WALK_EMOJIS = "**Signature** · {emojis}"
WRAPPED_WALK_RANKS = "### Ranks"
WRAPPED_RANK_LINE = "`#{rank}` {label}"
# Where the number stands that year, among the server's members and among everyone on Hall of Fame
WRAPPED_RANK_HERE = "top {percent} here"
WRAPPED_RANK_WORLDWIDE = "top {percent} worldwide"
WRAPPED_RANK_FAME = "fame rate"
# The ranks ladder: the member just ahead, the member, the member just behind
WRAPPED_LADDER_OTHER = "`{rank}` {member} {posts}"
WRAPPED_LADDER_OWN = "`{rank}` **{name} · {posts}**"
WRAPPED_WALK_RIVAL = " · rival, {ahead} ahead"
# The member ranked just ahead has as many posts, and is ahead only by the order ranks were given in
WRAPPED_WALK_RIVAL_LEVEL = " · rival, level on posts"
WRAPPED_WALK_LIGHTS = "### When the lights are on"
WRAPPED_WALK_BUSIEST = "busiest {month} ({posts})"
# A Discord timestamp, so each reader sees the hour in their own time
WRAPPED_WALK_HOUR = "around {time}"
WRAPPED_WALK_RUN = "longest run {days}"
# The reactions with their noun, so one reads "1 reaction"
WRAPPED_WALK_BEST = "### Brightest moment\n**{reactions}**"
WRAPPED_WALK_BEST_SPEED = "on the board in {time}"
# The ranks Wrapped keeps, by their key in user_ranks, in the order the card lists them
WRAPPED_RANK_LABELS = {"hallOfFameMessagePosts": "posts", "usersFans": "received",
                       "fanOfUsers": "given", "mostUsedChannels": "channels"}
WRAPPED_SQUARES_TITLE = "### {member}'s {year}, one square per day"
WRAPPED_SQUARES_LEGEND = "-# · none   ▒ one   ▓ two   █ three or more posts featured that day"
WRAPPED_SQUARES_STREAK = "**Longest run** · {days} in a row"
WRAPPED_SQUARES_WEEKDAY = "**Best day** · {weekday}"
WRAPPED_SQUARES_HOUR = "**Best hour** · {hour:02d}:00 UTC"
WRAPPED_SQUARES_MONTH = "**Busiest month** · {month}"
WRAPPED_TOP_TITLE = "### {member}'s top {count} of {year}"
WRAPPED_TOP_LINE = "**{rank}.** {count} reactions · {channel} · {date} · [Jump]({link})"
WRAPPED_CARD_GONE = "This Wrapped is no longer available."
WRAPPED_CARD_EMPTY = "No posts from {year} to show."
# A title for each Wrapped, the first that fits, in this order: the name, then why it was earned
WRAPPED_TITLE_HEADLINER = ("The Headliner", "The most featured member of the server this year.")
WRAPPED_TITLE_SHARPSHOOTER = ("The Sharpshooter", "{fame} of your messages reached the board.")
WRAPPED_TITLE_REGULAR = ("The Regular", "{posts} posts on the board this year.")
WRAPPED_TITLE_HYPE = ("The Hype Crew", "You gave more reactions than you got.")
WRAPPED_TITLE_EXPLORER = ("The Explorer", "Featured from {channels} different channels.")
WRAPPED_TITLE_RISING = ("The Rising Star", "On the board, and only getting started.")

# /troubleshoot, the Troubleshoot button (TROUBLESHOOT_BUTTON above), and the report sent when the bot joins
CHECK_TITLE = "🩺 Hall of Fame setup check"
# Posted in the board on join instead of the findings themselves, as everyone can read the board
CHECK_JOIN_NUDGE = ("⚠️ **Something may stop messages from reaching the Hall of Fame**, for example channels "
                    "the bot cannot read. Someone with the Manage Server permission can press **Troubleshoot** "
                    "below, or run {command}, to see what it is and how to fix it.")
CHECK_SUMMARY_OK = "Everything the bot needs is in place."
CHECK_SUMMARY_PROBLEMS = "Found {count} thing{plural} that can stop messages from reaching the board."
CHECK_FOOTER = "Fixed something? Press Troubleshoot or run /troubleshoot again to check."
CHECK_AND_MORE = " and {count} more"
CHECK_BOARD_MISSING_TITLE = "No board channel"
CHECK_BOARD_MISSING = ("The channel posts go to was deleted, or the bot can no longer see it. "
                       "Pick a channel with {command}.")
CHECK_BOARD_PERMISSIONS_TITLE = "The bot cannot post on the board"
CHECK_BOARD_PERMISSIONS = ("The bot is missing these permissions in {channel}: {missing}. "
                           "Grant them in the channel settings.")
CHECK_BOARD_OK_TITLE = "Board"
CHECK_BOARD_OK = "Posting to {channel}."
CHECK_BOARD_CLEANUP_TITLE = "The bot cannot keep the board clean"
CHECK_BOARD_CLEANUP = ("Chat in {channel} is off, but the bot does not have Manage Messages there, so messages "
                       "members send stay. Grant it, or allow chat with {command}.")
CHECK_CHANNELS_TITLE = "Reads {readable} of {total} channels"
CHECK_CHANNELS_ALL = "Reactions in every channel can count."
CHECK_CHANNELS_BLOCKED = "Members can see these, but the bot cannot, so reactions there never count: {channels}"
CHECK_CHANNELS_ROLE_FIX = "Giving the bot the {role} role opens {opens} of these {total}."
# When the role opens every channel listed, as "1 of these 1" read oddly
CHECK_CHANNELS_ROLE_FIX_ALL = "Giving the bot the {role} role opens {which}."
CHECK_CHANNELS_ROLE_FIX_IT = "it"
CHECK_CHANNELS_ROLE_FIX_ALL_OF_THEM = "all of them"
CHECK_CHANNELS_FIX = "Give the bot View Channel and Read Message History in them, or the role that opens them."
CHECK_CHANNELS_PRIVATE = ("{count} more {are} hidden from regular members too, such as staff channels, so the bot "
                          "is likely left out of them on purpose: {channels}")
CHECK_CHANNELS_MOSTLY_CLOSED = ("The bot cannot read {channels}\n"
                                "No regular role can see them either, but that is most of the server. If messages "
                                "there should reach the board, give the bot View Channel and Read Message History "
                                "in them, or the role that opens them.")
CHECK_CHANNELS_HIDDEN = ("Discord hides these from the bot, so it cannot tell whether members or only staff see them: "
                         "{channels}\nIf members chat in any of them, give the bot the role those members have, or "
                         "View Channel and Read Message History in them.")
CHECK_CHANNELS_HIDDEN_MOSTLY = ("The bot cannot see {channels}\n"
                                "That is most of the server. Discord does not tell the bot who else can see them, so "
                                "if messages there should reach the board, give the bot the role your members have, "
                                "or View Channel and Read Message History in them.")
CHECK_AGE_RESTRICTED_TITLE = "Age-restricted channels stay off the board"
CHECK_AGE_RESTRICTED = ("Messages in {channels} are not featured, because the board {board} is not age-restricted. "
                        "To feature them, mark the board age-restricted in its channel settings.")
CHECK_WEB_PRESENCE_TITLE = "The board can appear on the web"
CHECK_WEB_PRESENCE = ("This server is Discoverable, so Discord can show its public channels on a public web page "
                      "and in search results. Posts on {board} repost members' messages with their names. Choose "
                      "whether the board takes part under Server Settings > Web Presence.")
CHECK_EMPTY_WHITELIST_TITLE = "Every emoji counts for now"
CHECK_EMPTY_WHITELIST = ("Only whitelisted emojis are meant to count, but the whitelist is empty, so every emoji counts "
                         "until one is added with {whitelist}. To count every emoji on purpose, turn off {logic}.")
CHECK_DEAD_WHITELIST_TITLE = "Some whitelist entries never match"
CHECK_DEAD_WHITELIST = ("These whitelist entries are not a single emoji, so no reaction ever matches them: {entries}\n"
                        "Remove them with {remove} and add the emojis again with {add}, picked from the emoji picker.")
CHECK_ALL_WHITELIST_DEAD_TITLE = "No reaction counts"
CHECK_ALL_WHITELIST_DEAD = ("Only whitelisted emojis count, but no entry in the whitelist is a single emoji, so no "
                            "reaction ever matches and nothing reaches the board: {entries}\n"
                            "Clear the list with {clear} and add the emojis again with {add}, picked from the emoji "
                            "picker.")
CHECK_THRESHOLD_UNREACHABLE_TITLE = "No message can reach the threshold"
CHECK_THRESHOLD_UNREACHABLE = ("A message needs {threshold} reactions, but the server has {members} members, so "
                               "none can reach it. Lower it with {command}.")
CHECK_THRESHOLD_UNREACHABLE_WITHOUT_AUTHOR = ("A message needs {threshold} reactions, but the server has {members} "
                                              "members and the author's own reaction does not count, so none can "
                                              "reach it. Lower it with {command}, or count the author's reaction "
                                              "with {include}.")
CHECK_DAILY_LIMIT_TITLE = "Daily post limit reached"
CHECK_DAILY_LIMIT = "The board has had {limit} posts today, the most allowed in a day. Posting resumes at midnight UTC."
CHECK_NO_POSTS_TITLE = "No posts yet"
CHECK_NO_POSTS = ("No message has reached {threshold} reactions in the {days} days since the bot joined. "
                  "A lower threshold with {command} usually gets the board going.")
CHECK_NO_POSTS_YET_TITLE = "No posts yet"
CHECK_NO_POSTS_YET = "The bot joined recently. The first post appears once a message reaches the threshold."
CHECK_LAST_POST_TITLE = "Activity"
CHECK_LAST_POST = "Last post {when}, {total} in total."
CHECK_LAST_POST_STALE = "Nothing has reached the board in a month. If reactions are still coming in, try a lower threshold with {command}."

# The Why isn't this on the board? message command, named with WHY_MENU_NAME above
WHY_ON_COOLDOWN = "You just asked about a message. Try again in a few seconds."
WHY_IS_BOARD = "**This is a Hall of Fame post.** Posts on the board are not posted again."
WHY_CANNOT_READ = ("**The bot cannot read {channel}**, so reactions here never count. Someone with the Manage "
                   "Server permission can give the bot View Channel and Read Message History here, or run "
                   "{command} to find every channel like this.")
WHY_ALREADY_POSTED = "**This message is on the board:** {link}"
# The post is stored, but not in the board channel the server has now: the board was moved, or the post deleted
WHY_POSTED_ELSEWHERE = ("**This message was posted to the board**, but the post is no longer in {board}. The board "
                        "may have been moved to another channel, or the post deleted.")
WHY_MESSAGE_GONE = "**This message is gone**: it was deleted, or the bot can no longer see it."
WHY_HIDDEN = ("**This message was on the board, but is hidden** because it dropped to {count} of the {threshold} "
              "reactions needed. It comes back once it passes the threshold again.")
WHY_TOO_OLD = ("**This message is too old.** Only messages from the last {days} days can reach the board. "
               "Someone with the Manage Server permission can change that with {command}.")
WHY_BOT_MESSAGE = ("**Messages from bots are not posted here.** Someone with the Manage Server permission can "
                   "change that with {command}.")
WHY_NO_MEDIA = ("**Only messages with an image or video are posted here.** Someone with the Manage Server "
                "permission can change that with {command}.")
WHY_SYSTEM_MESSAGE = ("**Messages Discord posts on its own are not featured**, such as a member joining, a boost, "
                      "a pin or a poll closing, as they have no words of their own to show.")
WHY_AGE_RESTRICTED = ("**This message is in an age-restricted channel and the board is not**, so it is kept off "
                      "the board. Someone with the Manage Server permission can mark the board age-restricted in "
                      "its channel settings to feature these.")
WHY_FLAGGED_MEDIA = "**Discord flagged an image or video in this message as sensitive**, so the bot does not repost it."
WHY_NO_BOARD = ("**The board channel is missing**: it was deleted, or the bot can no longer see it. Someone with "
                "the Manage Server permission can pick a channel with {command}.")
WHY_CANNOT_POST = ("**The bot cannot post on the board.** It is missing {missing} in {channel}. Someone with the "
                   "Manage Server permission can run {command} for the details.")
WHY_DAILY_LIMIT = ("**The board reached its limit of {limit} posts today.** Posting resumes at midnight UTC, and the "
                   "next reaction after that posts this message if it still has enough.")
WHY_BELOW_THRESHOLD = "**Not enough reactions yet:** it has {count} of the {threshold} needed."
WHY_METHOD = "Counted as: {method}."
WHY_AUTHOR_NOT_COUNTED = "The author's own reaction does not count."
WHY_WHITELIST = "Only these emojis count: {emojis}."
# Says nothing about why, since a member's choice not to be featured is theirs alone to share
WHY_CANNOT_FEATURE = "**This message cannot be featured on the board.**"
# Only shown to the author, who made the choice
WHY_AUTHOR_OPTED_OUT = ("**You asked not to be featured**, so your messages are not posted. You can change that "
                        "with {command}.")
WHY_QUALIFIES = ("**This message qualifies** but has not been posted yet. A message is posted when it is reacted "
                 "to, so the next reaction posts it.")
