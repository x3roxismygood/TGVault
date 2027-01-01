import { sha256 } from "@noble/hashes/sha2.js";
import { bytesToHex } from "@noble/hashes/utils.js";

async function digest(blob) {
  const bytes = await blob.arrayBuffer();
  if (globalThis.crypto?.subtle)
    return new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  const hash = sha256.create();
  const view = new Uint8Array(bytes);
  const step = 1024 * 1024;
  for (let i = 0; i < view.length; i += step) {
    hash.update(view.subarray(i, i + step));
    await new Promise(resolve => setTimeout(resolve, 0));
  }
  return hash.digest();
}

export async function upload(uploader, send, status, clear, messages, row) {
  const { task, cancelToken } = uploader;
  const { file, session } = task;
  const { chunk_size: block, session_id: id } = session;
  const { token } = cancelToken;
  if (!Number.isSafeInteger(file.size) || !Number.isSafeInteger(block) || block <= 0)
    throw Error(messages.invalid);

  const count = Math.max(1, Math.ceil(file.size / block));
  let prefix = sha256.create();
  const slice = i => file.slice(i * block, Math.min(file.size, (i + 1) * block));
  const progress = loaded => {
    uploader.progress = { total: uploader.getProgressInfoItem(loaded, file.size || 1) };
    uploader.subscriber.onProgress(uploader.progress);
  };

  let index = 0;
  let state = await status(id);
  if (row && !state.complete && !state.expired) {
    row.uploaded(state);
    row.base = row.loaded;
    row.samples[0][1] = row.loaded;
  }
  if (state.expired) {
    clear();
    throw Error(messages.retry);
  }
  if (state.complete && !session.prefix) throw Error(messages.integrity);
  // Al volver a seleccionar el archivo, verifica todo el prefijo confirmado.
  if (session.prefix) {
    if (session.modified !== file.lastModified || !Number.isSafeInteger(session.next) || session.next < 1 || session.next > count)
      throw Error(messages.integrity);
    const next = session.next;
    const restart = state.complete ? next : Math.min(state.received, next, count - 1);
    if (row) {
      row.state = "verifying";
      row.verifying = true;
    }
    let saved;
    for (; index < next; index++) {
      await row?.checkpoint();
      token.throwIfRequested();
      if (index === restart) saved = prefix.clone();
      prefix.update(await digest(slice(index)));
      if (row) row.read = Math.min(file.size, (index + 1) * block);
    }
    if (bytesToHex(prefix.clone().digest()) !== session.prefix)
      throw Error(messages.integrity);
    if (row) row.verifying = false;
    if (state.complete) {
      if (next !== count) throw Error(messages.integrity);
      row?.uploaded(state);
      progress(file.size);
      return;
    }
    if (saved) {
      // La escritura pudo interrumpirse después de guardar el progreso local.
      index = restart;
      prefix = saved;
    }
  }

  for (; index < count; index++) {
    await row?.checkpoint();
    token.throwIfRequested();
    const chunk = slice(index);
    prefix.update(await digest(chunk));
    if (row) {
      row.read = Math.max(row.read, Math.min(file.size, (index + 1) * block));
      row.state = "uploading";
    }
    // Incluye el bloque en vuelo por si se pierde la respuesta del servidor.
    session.modified = file.lastModified;
    session.next = index + 1;
    session.prefix = bytesToHex(prefix.clone().digest());
    task.chunkProgress = [{ index: 0, loaded: Math.min(session.next * block, file.size) }];
    uploader.updateLocalCache();
    let retries = 0;
    let check = false;
    for (;;) {
      await row?.checkpoint();
      token.throwIfRequested();
      try {
        if (check) {
          state = await status(id);
          if (row) row.throttled = false;
          row?.uploaded(state);
          check = false;
          // Una respuesta perdida no obliga a cifrar y enviar de nuevo.
          if (state.complete || (state.received > index && index < count - 1 && state.repair === undefined))
            break;
        }
        if (state.repair !== undefined) {
          const repair = state.repair;
          if (repair > index) throw Error(messages.integrity);
          state = await send(id, { chunk: slice(repair), index: repair }, () => {}, token);
          row?.uploaded(state);
          if (state.complete || (repair === index && !state.wait)) break;
          continue;
        }
        if (state.full || state.wait) {
          // La consulta de capacidad también actualiza el panel.
          if (row) row.throttled = true;
          await new Promise(resolve => setTimeout(resolve, 1000));
          check = true;
          continue;
        }
        state = await send(id, { chunk, index }, e =>
          progress(Math.max(0, Math.min(file.size - 1, index * block + e.loaded))), token);
        row?.uploaded(state);
        if (!state.wait && state.repair === undefined) break;
      } catch (error) {
        if (token.reason || retries >= uploader.MAX_RETRIES) throw error;
        if (row) row.state = "retrying";
        check = true;
        await new Promise(resolve => setTimeout(resolve, 1000 * 2 ** retries++));
      }
    }
    if ((index + 1 === count) !== !!state.complete) throw Error(messages.integrity);
    progress(Math.min(file.size, (index + 1) * block));
  }
}
