import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const frontendDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const sourcePath = path.join(frontendDir, 'src', 'lib', 'crypto-random-uuid-polyfill.ts');
const typescript = createRequire(import.meta.url)('typescript');
const output = typescript.transpileModule(readFileSync(sourcePath, 'utf8'), {
	compilerOptions: { module: typescript.ModuleKind.ESNext, target: typescript.ScriptTarget.ES2022 },
}).outputText;
const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const originalCrypto = Object.getOwnPropertyDescriptor(globalThis, 'crypto');

try {
	Object.defineProperty(globalThis, 'crypto', {
		value: { getRandomValues: globalThis.crypto.getRandomValues.bind(globalThis.crypto) },
		configurable: true,
	});
	const polyfill = await import(
		`data:text/javascript;charset=utf-8,${encodeURIComponent(output)}`
	);

	if (!uuidPattern.test(globalThis.crypto.randomUUID())) {
		throw new Error('polyfill did not generate a UUID v4');
	}

	const installedUUID = globalThis.crypto.randomUUID;
	polyfill.installCryptoRandomUUID();
	if (globalThis.crypto.randomUUID !== installedUUID) {
		throw new Error('polyfill replaced an existing implementation');
	}

	Object.defineProperty(globalThis, 'crypto', { value: {}, configurable: true });
	await import(
		`data:text/javascript;charset=utf-8,${encodeURIComponent(output)}#math-random`
	);
	if (!uuidPattern.test(globalThis.crypto.randomUUID())) {
		throw new Error('Math.random fallback did not generate a UUID v4');
	}

	Object.defineProperty(globalThis, 'crypto', { value: undefined, configurable: true });
	await import(
		`data:text/javascript;charset=utf-8,${encodeURIComponent(output)}#undefined-crypto`
	);
	if (!uuidPattern.test(globalThis.crypto.randomUUID())) {
		throw new Error('polyfill did not install without globalThis.crypto');
	}
} finally {
	Object.defineProperty(globalThis, 'crypto', originalCrypto);
}
