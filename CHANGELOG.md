# Historial de cambios

## v0.1.0 - propuesta, sin publicar

### Correcciones

- Al salir de la papelera, mover retira la marca de borrado y copiar conserva el original. Si falta una carpeta de destino o un antepasado sigue en la papelera, Restaurar utiliza la raíz.
- Vaciar la papelera recorre las carpetas que realmente contiene. Ignora marcas antiguas de elementos activos o ausentes.
- Los enlaces de descarga usan el origen del navegador y sobreviven a la renovación de credenciales. Caducan por inactividad, cierre o caducidad de la sesión.
- Una nueva subida puede sustituir otra incompleta con el mismo destino tras cinco minutos de inactividad. La reanudación explícita desde la sesión original conserva los bloques recibidos. El último bloque confirmado admite reintentos sin duplicar el archivo.
- Las descargas en pausa liberan los turnos de transferencia. La web y la cola arrancan incluso durante una pausa de Telegram o sin red.
- El lanzador de Windows verifica Python y reinstala las dependencias cuando cambia su lista.
- La importación cierra el índice de origen incluso si falla. Los nombres generados respetan el límite de 255 caracteres.

### Operación y seguridad

- Nuevo comando local `privacy-reset --confirm` para volver al modo estándar si se pierde la clave. Los archivos privados anteriores conservan su cifrado.
- Límite de acceso por IP, proxies configurables, cabeceras de protección del navegador y compatibilidad con IPv6 entre corchetes.
- Menos consultas al importar y explorar. Las lecturas parciales reutilizan un bloque remoto verificado durante un máximo de 15 segundos.

### Antes de actualizar

Detén el servicio y conserva una copia protegida de todo `TD_HOME`. Al abrir el índice, los identificadores estables se guardan en una tabla auxiliar. Si ya existía la columna `sid`, sus valores se trasladan y `td_sessions` recupera las cuatro columnas que usa la versión anterior. También se crean tablas auxiliares para las subidas. Se conserva el formato de los bloques y de las claves. Para volver atrás, restaura la copia completa junto con la versión anterior.
