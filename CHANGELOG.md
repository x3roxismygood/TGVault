# Historial de cambios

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
