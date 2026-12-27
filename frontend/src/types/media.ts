export type MediaStatus = 'UPLOADING' | 'UPLOADED' | 'MODERATING' | 'QUEUED' | 'PROCESSING' | 'READY' | 'REJECTED' | 'FAILED';

export interface Media {
    id: string;
    title: string | null;
    status: MediaStatus;
    playbackUrl: string | null;
    duration: number | null;
    width: number | null;
    height: number | null;
    moderationScore?: number | null;
    moderationLabel?: string | null;
    failureReason?: string | null;
    createdAt: string;
    updatedAt: string;
}

export interface CreateUploadResponse {
    mediaId: string;
    presignedUrl: string;
    uploadStatus: string;
    createdAt: string;
    updatedAt: string;
}