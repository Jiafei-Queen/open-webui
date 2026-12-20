import { withChatExportElement } from './chatExport';

export const CHAT_IMAGE_EXPORT_WIDTH = 800;
export const CHAT_IMAGE_JPEG_QUALITY = 0.85;

const MAX_SCALE = 2;
const MIN_SCALE = 0.5;
const MAX_CANVAS_SIDE = 16384;
const MAX_CANVAS_AREA = 32_000_000;
const SLICE_CSS_HEIGHT = 4096;

export class ChatExportTooLongError extends Error {
	constructor() {
		super('Chat is too long to export as a single image');
		this.name = 'ChatExportTooLongError';
	}
}

export const getChatImageScale = (width: number, height: number): number | null => {
	if (!(width > 0) || !(height > 0)) {
		return null;
	}

	const scale = Math.min(
		MAX_SCALE,
		MAX_CANVAS_SIDE / Math.max(width, height),
		Math.sqrt(MAX_CANVAS_AREA / (width * height))
	);

	if (!Number.isFinite(scale) || scale < MIN_SCALE) {
		return null;
	}

	return Math.floor(scale * 20) / 20;
};

export const createChatImage = async (container: HTMLElement): Promise<Blob> => {
	return withChatExportElement(container, async (element) => {
		await document.fonts?.ready;

		const bounds = element.getBoundingClientRect();
		const width = Math.ceil(bounds.width) || CHAT_IMAGE_EXPORT_WIDTH;
		const height = Math.ceil(Math.max(element.scrollHeight, bounds.height));
		const scale = getChatImageScale(width, height);

		if (!scale) {
			throw new ChatExportTooLongError();
		}

		const { default: html2canvas } = await import('html2canvas-pro');
		const isDarkMode = document.documentElement.classList.contains('dark');
		const backgroundColor = isDarkMode ? '#000' : '#fff';
		const pixelWidth = Math.max(1, Math.round(width * scale));
		const pixelHeight = Math.max(1, Math.round(height * scale));

		const canvas = document.createElement('canvas');
		canvas.width = pixelWidth;
		canvas.height = pixelHeight;

		const context = canvas.getContext('2d');
		if (!context) {
			throw new Error('Image export failed');
		}

		context.fillStyle = backgroundColor;
		context.fillRect(0, 0, pixelWidth, pixelHeight);

		const slicePixelHeight = Math.max(1, Math.floor(SLICE_CSS_HEIGHT * scale));
		for (let pixelY = 0; pixelY < pixelHeight; pixelY += slicePixelHeight) {
			const targetPixelHeight = Math.min(slicePixelHeight, pixelHeight - pixelY);
			const sourceCanvas = await html2canvas(element, {
				backgroundColor,
				useCORS: true,
				logging: false,
				scale,
				width,
				height: targetPixelHeight / scale,
				y: pixelY / scale,
				ignoreElements: (current) =>
					current.parentElement === document.body &&
					current !== element &&
					!['STYLE', 'LINK'].includes(current.tagName)
			});

			context.drawImage(
				sourceCanvas,
				0,
				0,
				sourceCanvas.width,
				sourceCanvas.height,
				0,
				pixelY,
				pixelWidth,
				targetPixelHeight
			);
		}

		return new Promise<Blob>((resolve, reject) =>
			canvas.toBlob(
				(result) => (result ? resolve(result) : reject(new Error('Image export failed'))),
				'image/jpeg',
				CHAT_IMAGE_JPEG_QUALITY
			)
		);
	});
};
