# Cómo contribuir

Crea una rama desde `main`. Si vas a corregir un fallo, escribe primero una prueba que lo reproduzca y haz un cambio por problema. Los mensajes al usuario y la documentación van en español.

## Probar los cambios

Necesitas Python 3.11 o posterior de 64 bits, mejor en un entorno virtual:

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
ruff check drive tests
ruff format --check drive tests
```

Las pruebas usan carpetas temporales, puertos libres y un Telegram simulado. `TEST_INDEX` solo hace falta para probar la importación desde T-Drive; no subas nunca ese archivo.

Las pruebas de navegador requieren Google Chrome y el Firefox de Playwright. Si no está instalado Playwright, pytest las omite. Para incluirlas en la ejecución anterior, prepara el entorno antes de lanzar pytest.

```sh
python -m pip install playwright==1.56.0
python -m playwright install firefox
```

Para la parte del navegador necesitas Node.js 24 y Yarn Classic 1.22.22:

```sh
cd webcrypto
yarn install --frozen-lockfile --ignore-scripts
yarn test
yarn build
```

Si cambias algo ahí, incluye los cambios generados en `drive/vault.js` y `drive/setup.js`. Prueba en un navegador el acceso, las vistas previas y Preferencias. Si modificas el asistente, comprueba también una instalación nueva y otra que recupera una copia. Mantén las mismas claves en todos los idiomas.

Ten presente que hay instalaciones en uso: los cambios en la base de datos deben migrarlas, y las claves y bloques existentes tienen que seguir funcionando. No modifiques los archivos originales de la interfaz ni sus sumas.

## Comprobaciones específicas

- Para actualizar la interfaz, sigue la [guía de Cloudreve](docs/UPDATING_CLOUDREVE.md). Prueba los puntos de integración de `drive/compat.py` con una distribución candidata aislada antes de sustituir la estable.
- Si cambias la sincronización, prueba el cambio entre [bases de datos](docs/DATABASE_MANAGEMENT.md) y la restauración en otro directorio sin acceso a los archivos locales de origen.
- Para medir el coste de las comprobaciones, ejecuta `python -m tests.benchmark_integrity`. El [simulador de Telegram](docs/INTEGRITY.md#coste-medido) sirve para comparar configuraciones en el mismo equipo. Separa sus resultados de las pruebas con una cuenta real autorizada.
- Para el [instalador de Windows](docs/INSTALLATION.md#compilar-y-comprobar-el-msi), distingue la extracción y la prueba del entorno incluido de la instalación, actualización y desinstalación del servicio en una máquina virtual limpia.

## Al abrir un pull request

Cuenta qué fallaba, cómo lo has probado y qué queda pendiente. Usa datos inventados. Los problemas de seguridad no van en público: mira [Seguridad](SECURITY.md).

## Publicar una versión

1. Comprueba que se incluye la [licencia GPL-3.0-only](LICENSE) de TGVault y revisa la redistribución de la interfaz.
2. Iguala `drive.__version__` con el [historial de cambios](CHANGELOG.md) y comprueba que la CI pasa.
3. Sube una etiqueta que empiece por `v`. GitHub ejecuta las pruebas y, si existe `LICENSE`, publica el ZIP y `SHA256SUMS`.
4. Comprueba la descarga con `sha256sum -c SHA256SUMS`, o con `Get-FileHash` en PowerShell.
