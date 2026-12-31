# Interfaz web de Cloudreve 4.20.0

Esta carpeta contiene únicamente la distribución de la interfaz, el código fuente correspondiente y la [licencia GPL v3](LICENSE) de [Cloudreve](https://github.com/cloudreve/cloudreve/tree/4.20.0). Los derechos corresponden a sus respectivos autores.

- [web.zip](web.zip) contiene los recursos estáticos sin modificar obtenidos con el comando oficial `cloudreve eject` de la [versión 4.20.0](https://github.com/cloudreve/cloudreve/releases/tag/4.20.0). Se comprimió el contenido de `data/statics/` desde la raíz, sin incluir el servidor ni su configuración.
- [source.tar.gz](source.tar.gz) contiene el [código fuente de la interfaz](https://github.com/cloudreve/frontend/tree/092c1f54dfbead46213fc7d389283d8528779fc9), correspondiente al submódulo `assets` de esa versión. Incluye los archivos de compilación y dependencias declaradas.
- TGVault lee los recursos desde el ZIP. Al servir el HTML sustituye las variables de título, descripción e iconos. Los puntos de extensión `siteScript` y `sidebar_bottom` permiten adaptar la navegación, el indicador de espacio y el botón «Nuevo» desde [sidebar.html](../../drive/sidebar.html) sin modificar el ZIP. La API y la gestión de cuentas y almacenamiento se implementan en Python.

Al servir `sw.js`, TGVault antepone [el controlador de transferencias privadas](../../drive/vault-worker.js) y actualiza la revisión de `index.html` en la caché de Workbox. El [código de Preferencias](../../webcrypto) se carga desde el propio servidor. El ZIP permanece intacto.

El HTML servido también carga directamente las hojas de estilo para que la política de seguridad pueda autorizar los scripts en línea por su SHA-256 sin habilitar manejadores de eventos en línea.

## Separación de componentes

- El catálogo SQLite, la cola y la conexión a Telegram se ejecutan en Python y no importan módulos de Cloudreve. El explorador se comunica con la API mediante HTTP. Estos componentes son candidatos a una revisión de licencia independiente.
- La integración web en `drive/tgvault.py` sirve el HTML adaptado y concatena los dos controladores en `sw.js`. Las extensiones de la barra y Preferencias dependen del DOM de Cloudreve. Conviene revisar esta distribución en conjunto antes de aplicar una licencia permisiva al código propio.
- Al redistribuir la interfaz, conserva su licencia, sus avisos, el código fuente correspondiente y las instrucciones de compilación. Que los ZIP originales no cambien no resuelve por sí solo si el resultado servido constituye una obra combinada. Consulta los [apartados 5 y 6 de la GPLv3](https://opensource.org/license/gpl-3-0).

## Compilación

Para reconstruir la interfaz, descomprime el código fuente y ejecuta estos comandos desde su carpeta con Node.js y Yarn Classic. El resultado estará en `build/`.

```sh
yarn install --frozen-lockfile
yarn version --new-version 4.20.0 --no-git-tag-version
NODE_OPTIONS=--max-old-space-size=8192 yarn run build
```

Para más detalles consulta el [script de compilación original](https://github.com/cloudreve/cloudreve/blob/4ed77c12b03fc4bba6b42cc06b941e35166aa2ad/.build/build-assets.sh).

## SHA-256 de los archivos incluidos

```text
94e7948f7ec1687cec1b5fcae2445c863ae433993b8044e434a97768f9658212  web.zip
032aad5b8cc17966a4d8c588f5b677f2680d0796c81b8107660bfbff2e01aa3f  source.tar.gz
```
