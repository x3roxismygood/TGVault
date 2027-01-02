# Historial de cambios

## Próxima versión

### Instalación y configuración

- El instalador de Windows x64 incluye las dependencias, registra el servicio TGVault y añade un acceso directo al menú Inicio. Al desinstalar se conserva la carpeta de datos.
- El asistente del navegador permite crear el administrador, vincular Telegram por QR o teléfono y configurar la protección y las copias. Docker Compose arranca el asistente en instalaciones nuevas.
- **Configuración → Acerca de** muestra la versión, el estado del servicio y la cola, las licencias y los enlaces del proyecto. Puedes buscar actualizaciones o activar la consulta diaria a GitHub.

### Bases de datos

- El asistente busca las copias de Mensajes guardados y permite elegir cuál recuperar sin escribir comandos.
- Una misma cuenta puede guardar varias bases de datos con nombres distintos. En Preferencias puedes cambiar de base, renombrarla, descargar una copia y eliminar una copia de Telegram sin borrar los bloques.

### Integridad y transferencias

- Las subidas y las descargas pueden comprobar los segmentos de cada documento con las huellas SHA-256 de Telegram. Ambas comprobaciones vienen activadas y se pueden ajustar por separado en Preferencias.
- El menú de archivos permite verificar una selección o una carpeta, seguir el progreso y cancelar la comprobación.
- El panel de transferencias distingue los datos recibidos por el servidor, los confirmados por Telegram y los entregados al navegador. Muestra la velocidad, el tiempo restante y los errores.
- Las subidas y las descargas pueden avanzar a la vez. Al saltar en un vídeo se cancelan las lecturas que ya no se necesitan y se reutilizan los bloques recientes.
- Las descargas largas ya no mantienen abierto el evento del navegador que podía interrumpirlas a los cinco minutos.
- El visor de PDF vuelve a abrir los documentos desde la pestaña desbloqueada.
- Las subidas ya no se detienen en 10.000 bloques (312,5 GiB). Se mantienen los bloques de 32 MiB y los archivos existentes.
- La cola envía y libera bloques durante la subida. Al reanudar, el navegador comprueba el archivo seleccionado antes de continuar.
- Si se pierde la confirmación de un envío, TGVault comprueba si el bloque ya está en Mensajes guardados antes de repetirlo.
- Las descargas parciales y los saltos en vídeos acceden directamente al bloque solicitado.
- La base de datos se actualiza al arrancar. Las copias grandes se preparan y restauran en disco.

### Interfaz

- Se corrige el contorno del campo de contraseña al recibir el foco.
- Se añade una herramienta para comprobar las adaptaciones de Cloudreve con otras versiones de la interfaz sin reemplazar la incluida.

## v0.1.0 - 1 de Enero de 2027

### Novedades

- Tres modos de seguridad: Estándar, Aumentada y Máxima.
- Verificación en dos pasos, cambio de contraseña y cierre de otras sesiones.
- Preferencias y perfil renovados, con apodo y foto, y mejor navegación en el móvil.
- El acceso es ahora con nombre de usuario en lugar de correo.
- Copia de la base de datos en Mensajes guardados, con restauración al vincular Telegram.
- La base de datos pasa a llamarse `tgvault.db` y se cifra en los modos Aumentada y Máxima.
- Al eliminar un archivo para siempre puedes conservar sus bloques en Telegram.
- Nuevo comando `privacy-reset --confirm` por si pierdes la clave.
- Las direcciones usan `tgvault://` y se han ocultado las opciones que no funcionaban.

### Correcciones

- Vaciar la papelera ya no puede borrar cosas que habías sacado o restaurado.
- Los enlaces de descarga siguen funcionando al renovarse la sesión.
- Una subida abandonada ya no bloquea su nombre durante un día.
- Las descargas en pausa no frenan al resto ni acumulan memoria.
- La web arranca aunque no haya red o Telegram esté en pausa.
- `TGVault.cmd` comprueba la versión de Python y reinstala dependencias cuando cambian.

### Seguridad y rendimiento

- Límite de intentos de acceso por IP, proxies configurables y cabeceras de protección en el navegador.
- Admite IPv6 en `TD_LISTEN`.
- Importar y explorar requiere muchas menos consultas.

Detén el servicio y guarda una copia protegida de todo `TD_HOME`. La base de datos se convierte al arrancar. Para volver atrás, restaura esa copia junto con la versión anterior.
