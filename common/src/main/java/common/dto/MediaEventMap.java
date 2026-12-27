package common.dto;

import java.io.Serializable;

public record MediaEventMap(
        String mediaId,
        String masterPlaylistKey,
        String bucketName,
        String status,
        String failureReason,
        MediaMetadata metadata,
        Double moderationScore,
        String moderationLabel
)
implements Serializable {
    public MediaEventMap(
            String mediaId,
            String masterPlaylistKey,
            String bucketName,
            String status,
            String failureReason,
            MediaMetadata metadata
    ) {
        this(mediaId, masterPlaylistKey, bucketName, status, failureReason, metadata, null, null);
    }
}
