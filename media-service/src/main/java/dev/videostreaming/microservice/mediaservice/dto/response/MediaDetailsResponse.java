package dev.videostreaming.microservice.mediaservice.dto.response;

import java.time.Instant;

public record MediaDetailsResponse(
        String id,
        String title,
        String status,
        String playbackUrl,
        Double duration,
        Integer width,
        Integer height,
        Double moderationScore,
        String moderationLabel,
        String failureReason,
        Instant createdAt,
        Instant updatedAt
) {
}
