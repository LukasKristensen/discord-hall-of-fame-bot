import discord as discord
import validation
from enums import calculation_method_type
from repositories import server_config_repo


def filter_whitelisted_reactions(reactions: list[discord.Reaction], config: dict) -> list[discord.Reaction]:
    """
    Keep only the reactions using a whitelisted emoji when the custom emoji check logic is enabled.
    :param reactions:
    :param config: The reaction related server configuration
    :return: The reactions that should be counted
    """
    if not config.get("custom_emoji_check_logic"):
        return reactions

    whitelisted_emojis = config.get("whitelisted_emojis") or []
    if len(whitelisted_emojis) == 0:
        return reactions

    whitelist = {str(emoji) for emoji in whitelisted_emojis}
    # A custom emoji keeps its ID when it is renamed but its tag changes, so it is matched by ID as well.
    # Matching the tag alone would silently stop counting a whitelisted emoji the moment it is renamed
    whitelisted_ids = {emoji_id for emoji_id in map(validation.custom_emoji_id, whitelist) if emoji_id}

    def is_whitelisted(reaction) -> bool:
        tag = str(reaction.emoji)
        if tag in whitelist:
            return True
        emoji_id = validation.custom_emoji_id(tag)
        return emoji_id is not None and emoji_id in whitelisted_ids

    return [reaction for reaction in reactions if is_whitelisted(reaction)]


async def users_of(reaction: discord.Reaction, reactors: dict = None) -> list:
    """
    Who put a reaction on. Asking Discord costs a request per reaction and per hundred users
    :param reaction: The reaction
    :param reactors: The users of each of the message's reactions by emoji, when they were already read from
        Discord, so they are not asked for again
    """
    if reactors is not None:
        return reactors[reaction.emoji]
    return [user async for user in reaction.users()]


async def author_has_reacted(reaction: discord.Reaction, author_id: int, reactors: dict = None) -> bool:
    """
    Check whether the author of a message is among the users of a reaction.
    Only called when the author should be excluded, as it costs an API request per reaction.
    :param reaction:
    :param author_id:
    :param reactors: The users of each reaction by emoji, when already read from Discord
    :return: True if the author reacted
    """
    if reactors is not None:
        return any(user.id == author_id for user in reactors[reaction.emoji])
    async for user in reaction.users():
        if user.id == author_id:
            return True
    return False


# todo: make this return either a single emoji or null
def most_reacted_emoji(reactions: list[discord.Reaction], guild_id, connection, config: dict = None) -> discord.Reaction.emoji:
    """
    Returns the reaction with the most reactions.
    :param reactions:
    :param guild_id:
    :param connection:
    :param config: The reaction related server configuration, fetched when not supplied
    :param reactors: The users of each reaction by emoji, when already read from Discord
    :return:
    """
    config = config if config is not None else server_config_repo.get_reaction_config(connection, guild_id)
    reactions = filter_whitelisted_reactions(reactions, config)

    if len(reactions) == 0:
        return ""
    if len(reactions) == 1:
        return reactions[0].emoji

    biggest = reactions[0]
    for reaction in reactions[1:]:
        if reaction.count > biggest.count:
            biggest = reaction

    return biggest.emoji


async def total_reaction_count(message: discord.Message, guild_id, connection, config: dict = None,
                               reactors: dict = None) -> int:
    """
    Returns the total number of reactions, taking into account the custom emoji check logic and whitelisted emojis.
    :param message:
    :param guild_id:
    :param connection:
    :param config: The reaction related server configuration, fetched when not supplied
    :param reactors: The users of each reaction by emoji, when already read from Discord
    :return:
    """
    config = config if config is not None else server_config_repo.get_reaction_config(connection, guild_id)
    include_author_in_threshold = config.get("include_author_in_reaction_calculation")
    reactions = filter_whitelisted_reactions(message.reactions, config)

    total_count = 0
    for reaction in reactions:
        react_count = reaction.count
        if not include_author_in_threshold and await author_has_reacted(reaction, message.author.id, reactors):
            react_count -= 1
        total_count += react_count

    return total_count


async def unique_reactor_count(message: discord.Message, connection, config: dict = None, reactors: dict = None) -> int:
    """
    Returns the number of unique reactors for a message, excluding the author if configured.
    :param message:
    :param connection:
    :param config: The reaction related server configuration, fetched when not supplied
    :param reactors: The users of each reaction by emoji, when already read from Discord
    :return:
    """
    config = config if config is not None else server_config_repo.get_reaction_config(connection, message.guild.id)
    include_author_in_threshold = config.get("include_author_in_reaction_calculation")
    reactions = filter_whitelisted_reactions(message.reactions, config)

    unique_users = set()
    for reaction in reactions:
        for user in await users_of(reaction, reactors):
            if not include_author_in_threshold and user.id == message.author.id:
                continue
            unique_users.add(user.id)
    return len(unique_users)


async def most_reacted_emoji_from_message(message: discord.Message, connection, config: dict = None,
                                          reactors: dict = None) -> int:
    """
    Returns the most reactions from the highest reacted emoji in a message.
    :param message:
    :param connection:
    :param config: The reaction related server configuration, fetched when not supplied
    :param reactors: The users of each reaction by emoji, when already read from Discord
    :return:
    """
    config = config if config is not None else server_config_repo.get_reaction_config(connection, message.guild.id)
    include_author_in_threshold = config.get("include_author_in_reaction_calculation")
    reactions = filter_whitelisted_reactions(message.reactions, config)

    max_reaction_count = 0
    for reaction in reactions:
        react_count = reaction.count
        if not include_author_in_threshold and await author_has_reacted(reaction, message.author.id, reactors):
            react_count -= 1
        max_reaction_count = react_count if react_count > max_reaction_count else max_reaction_count

    return max_reaction_count


async def reaction_count(message, connection, config: dict = None, reactors: dict = None) -> int:
    """
    Returns the reaction count of a message based on the server configuration.
    :param message:
    :param connection:
    :param config: The reaction related server configuration, fetched when not supplied
    :param reactors: The users of each reaction by emoji, when already read from Discord
    :return:
    """
    config = config if config is not None else server_config_repo.get_reaction_config(connection, message.guild.id)
    calculation_method = config.get("reaction_count_calculation_method")

    if calculation_method == calculation_method_type.TOTAL_REACTIONS:
        return await total_reaction_count(message, message.guild.id, connection, config, reactors)
    if calculation_method == calculation_method_type.UNIQUE_USERS:
        return await unique_reactor_count(message, connection, config, reactors)
    return await most_reacted_emoji_from_message(message, connection, config, reactors)
