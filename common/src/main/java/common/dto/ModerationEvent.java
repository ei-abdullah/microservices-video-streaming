package common.dto;

import java.io.Serializable;
import java.util.Map;

public record ModerationEvent(
        String eventName,
        Map<String, Object> vars
) implements Serializable {
}
