# Contribuir a TGVault

Crea una rama desde `main`. Para corregir un fallo, reproduce primero el caso con una prueba y separa los cambios por problema. Escribe en español los mensajes al usuario y la documentación.

## Comprobar el cambio

Usa un entorno virtual con Python 3.11 o posterior de 64 bits. Desde la raíz ejecuta lo siguiente.

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
ruff check drive tests
ruff format --check drive tests
```

Las pruebas usan directorios temporales, puertos libres y Telegram simulado. Deja `TEST_INDEX` sin definir salvo que quieras probar la importación de un índice de T-Drive de prueba. Nunca subas ese índice.

Para el cliente usa Node.js 24 y Yarn Classic 1.22.22.

```sh
cd webcrypto
yarn install --frozen-lockfile --ignore-scripts
yarn test
yarn build
```

Incluye `drive/vault.js` si cambias el cliente. Comprueba en un navegador el acceso, las vistas previas y Preferencias. Conserva los archivos originales de la interfaz y sus sumas. Los cambios en SQLite deben admitir instalaciones previas. Mantén la compatibilidad con las claves y los bloques existentes.

## Revisión y publicación

Describe qué fallaba, cómo lo probaste y qué queda pendiente. Usa ejemplos ficticios. Consulta [Seguridad](SECURITY.md) para problemas que requieran comunicación privada.

Antes de publicar, revisa la licencia del código propio y la redistribución de la interfaz, sincroniza `drive.__version__` con el historial de cambios y comprueba la CI. Al subir una etiqueta de versión que empiece por `v`, GitHub ejecuta las pruebas y, si existe `LICENSE`, publica el ZIP y `SHA256SUMS`. Verifica la descarga con `sha256sum -c SHA256SUMS` o compara la suma con `Get-FileHash` en PowerShell.
