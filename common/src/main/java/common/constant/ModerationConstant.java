package common.constant;

public class ModerationConstant {
    public static final String EXCHANGE = "moderation.exchange";
    public static final String QUEUE = "moderation.queue";
    public static final String ROUTING_KEY = "moderation.*";

    // ROUTING KEYS
    public static final String ROUTING_KEY_CHECK_MEDIA = "moderation.check";

    // EVENT NAMES
    // Sent by the media service to the moderation service
    public static final String EVENT_MODERATE_MEDIA = "MODERATE_MEDIA";
}
