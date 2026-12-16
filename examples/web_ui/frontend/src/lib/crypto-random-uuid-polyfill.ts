function randomUUID(): `${string}-${string}-${string}-${string}-${string}` {
	const bytes = new Uint8Array(16);
	if (typeof crypto.getRandomValues === 'function') {
		crypto.getRandomValues(bytes);
	} else {
		for (let index = 0; index < bytes.length; index++) {
			bytes[index] = Math.floor(Math.random() * 256);
		}
	}
	bytes[6] = (bytes[6] & 0x0f) | 0x40;
	bytes[8] = (bytes[8] & 0x3f) | 0x80;

	let uuid = '';
	for (const byte of bytes) {
		uuid += byte.toString(16).padStart(2, '0');
	}
	return `${uuid.slice(0, 8)}-${uuid.slice(8, 12)}-${uuid.slice(12, 16)}-${uuid.slice(16, 20)}-${uuid.slice(20)}`;
}

export function installCryptoRandomUUID(): void {
	if (typeof globalThis.crypto?.randomUUID === 'function') {
		return;
	}
	if (!globalThis.crypto) {
		Object.defineProperty(globalThis, 'crypto', { value: {}, configurable: true });
	}
	Object.defineProperty(globalThis.crypto, 'randomUUID', {
		value: randomUUID,
		configurable: true,
	});
}

installCryptoRandomUUID();
