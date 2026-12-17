# Observabilidad de HU

El harness añade `observabilidad.json` y `observabilidad.md` al paquete de evidencia del intento vigente al preparar el cierre local. La captura nativa se prepara por defecto al iniciar o reanudar una HU, salvo desactivación explícita. Un reporte sin captura conserva el candidato, las fuentes comprobadas y los datos disponibles. Un reporte parcial conserva lo observado. La cobertura es informativa y los gates existentes mantienen sus propios criterios.

## Preparación de los hooks

Prepara los hooks desde el checkout de la HU, con el intérprete local seleccionado:

```powershell
python -B scripts/crea/observabilidad.py preview-hooks --repo .
python -B scripts/crea/observabilidad.py preview-hooks --repo . --review-output .crea/observabilidad/revision/hooks-revisados.json
```

El primer comando lista los seis eventos y muestra el comando Windows decodificado. El segundo prepara el JSON y su recibo en la carpeta local. Revisa el diff contra `.codex/hooks.json` y cualquier configuración inline. Después de revisar y autorizar la configuración local, ejecuta `python -B scripts/crea/observabilidad.py aplicar-hooks --repo . --review-output .crea/observabilidad/revision/hooks-revisados.json`. El comando verifica las huellas JSON y TOML antes de aplicar y conserva los grupos ajenos. Usa **Review hooks** o **Settings → Hooks** en Desktop para la confianza nativa. El setup no activa hooks ni modifica el almacén de confianza. Si un administrador restringe hooks, registra la condición y usa el flujo habitual.

Abrir otro chat o cambiar de rama en el mismo checkout conserva la configuración
local y la definición confiada si siguen intactas. Para un clon en otra carpeta,
prepara la configuración allí. El comando preparado incluye la ruta del checkout
y del intérprete, así que una ruta distinta cambia la definición que Desktop
revisa. En un worktree vinculado, comprueba el origen en el panel de hooks.
Codex puede descubrir hooks del checkout principal y las definiciones se combinan.
La configuración nativa generada para una persona queda local en
`.codex/hooks.json`. Si esa ruta ya está versionada, conserva los cambios del
equipo y reconcilia el archivo antes de aplicar la propuesta.

Para preparar el retiro, añade `--restore-receipt .crea/observabilidad/revision/hooks-revisados.json.receipt.json` y elige un `--review-output` nuevo. Revisa y aplica manualmente el resultado. Los grupos modificados desde su revisión generan conflicto. Si inicialmente no existía el archivo y la propuesta de retiro queda vacía, se puede retirar únicamente el archivo propio tras contrastar el diff.

## Raíz y ciclo del orquestador

`python -B scripts/crea/observabilidad.py raiz --repo .` informa la raíz Git exacta y el estado `no_verificado` de apertura en Codex. Abre esa carpeta si el host no puede confirmarlo. Consultar el estado con «python -B scripts/crea/observabilidad.py estado --repo . --change <change>».
El CLI detecta CODEX_THREAD_ID. Usa --session únicamente para indicar una sesión real cuando la detección automática no sea suficiente. Activa significa que se registró un evento atribuible. Parcial indica captura solicitada y pendiente
de configuración, confianza o eventos. Bloqueada identifica un impedimento local de captura.
El trabajo y los informes de cierre continúan en cualquiera de esos estados.

El orquestador invoca `workflow` con el change y marker `start`, `begin`, `end`, `bind`, `unbind`, `checkpoint`, `pause`, `resume` o `finish`, con JSON por stdin. Cada begin/end usa `event_id` real y estable; cuando falta, registra el diagnóstico sin atribuir la fase. Las operaciones explícitas bind/unbind requieren `at` con zona horaria. Start reutiliza el run de la HU y fija el instante inicial de vínculo. Si no se dispone de ID de sesión, informa `no_proporcionada` y no inventa un vínculo. La operación no concede confianza ni demuestra observación del host.

Al reanudar, una ejecución heredada en false pasa a true desde ese momento cuando
no consta una desactivación explícita. La preferencia explícita se conserva hasta
una petición de reactivación. Para desactivar o reactivar durante la HU, repetir
workflow start con el mismo change y sesión vinculada, enviando respectivamente
{"captura_habilitada": false} o {"captura_habilitada": true, "reactivar_captura": true}.
La preferencia se aplica a los eventos de las sesiones ya vinculadas y conserva el
historial capturado antes del cambio.

## Registro explícito de la ejecución

Registrar marcas desde la raíz con el identificador de cambio exacto y un ID estable por ejecución. Las claves se suministran por stdin como JSON. Usar IDs obtenidos de la sesión o despacho real.

| Acción `--marker` | Datos de entrada |
| --- | --- |
| `start` | `captura_habilitada` (booleano, true por defecto). Opcionales `proyecto`, `hu`, `desarrollador`, `version_harness`, `proveedor`, `autenticacion`. |
| `bind` / `unbind` | `sesion`, `at` UTC. Registrar el vínculo antes de consumir el turno. Reusar el ID de ejecución al reabrir un chat. Cerrar el vínculo cuando el chat se reasigne. |
| `begin` / `end` | `fase`, `rol`, `intento_fase`, `sesion` y, cuando se conozcan, `hilo`, `agente` y `esfuerzo`. Mantener las mismas claves de identidad en ambos hitos. |
| `approval_requested` / `approval_recorded` | Las mismas claves de la fase y, cuando exista, `referencia` al registro de decisión de la HU. |

```powershell
'{"captura_habilitada":true,"proyecto":"ejemplo"}' | python -B scripts/crea/observabilidad.py marcar --repo . --change hu-ejemplo --run ejecucion-1 --marker start
```

Las fases admitidas son `explore`, `propose`, `update`, `apply`, `test`, `verify`, `sync` y `archive`. Registrar el intento correspondiente antes de despachar al rol y cerrarlo al recibirlo. Conservar el mismo run al reanudar y vincular explícitamente la sesión nueva si corresponde. Un fork necesita vínculo propio. El modelo observado procede del hook. El esfuerzo configurado se registra como declaración de fase. La latencia del intento es un intervalo entre hooks y puede incluir parte de su sobrecarga. Las sumas de duraciones pueden solaparse.

## Consolidación y entrega

`entrega.py prepare-setup-evidence` materializa ambos documentos en el paquete
local del intento vigente a partir del gate revisado y de la captura disponible.
El manifiesto incluye ambos archivos, el corte y sus hashes. El paquete se
prepara en `.crea/diagnosticos/` y se copia al checkout auxiliar para la entrega
autorizada. Esto conserva el árbol funcional del checkout donde se corrieron
las pruebas. Si hay más de una ejecución, indicar `--observability-run`.
Incluir sus rutas y hashes en el alcance publicado que se presenta para
autorización de setup. Tras registrar commit o PR, añadir el hito al expediente de entrega y referenciar el corte aprobado.

Para repetir un corte existente de forma local usar `python -B scripts/crea/observabilidad.py generar --repo . --cut <sha256>`. Las colisiones de bytes se reportan como error de operación. Revisar el corte existente antes de preparar otro y preservar los bytes que ya se aprobaron. La cobertura baja, ausencia de hooks o falta de datos generan un reporte válido con marcas explícitas.

Opcionalmente, `prepare-setup-evidence --observability-measurements .crea/observabilidad/<archivo>.json` admite lecturas de cuota y evidencia de tarifa/facturación. Para un corte autónomo, `generar` acepta ese archivo con `--mediciones`. Las lecturas llevan `bucket`, `source`, `window_minutes`, `used_pct`, `at` y `resets_at`. Para atribuir una variación a la HU se requiere una referencia a evidencia de aislamiento en la misma ventana. El costo estimado se calcula con proveedor, modelo, nivel, moneda, vigencia, tarifa y componentes observados compatibles. La facturación se informa como dato aparte respaldado por evidencia. Los porcentajes del gráfico representan tokens observados.

La captura conserva solo campos permitidos y seudonimiza identificadores de sesión, petición y agente. Los registros y cortes operativos viven en `.crea/observabilidad/`, excluida de Git. Conservarlos mientras se revise y reproduzca el corte; después gestionar su retiro local conforme a la retención del equipo. Las pruebas del setup usan fixtures sintéticos. La emisión nativa en Desktop se comprueba por separado con confianza explícita.

[Esquema de observabilidad](plantillas/observabilidad.schema.json) · [Entrega de setup](entrega-git.md#pr-de-setup-de-la-hu)

La comprobación de hooks usa el intérprete registrado en el binding local.
Si el checkout ya tiene la definición vigente, se reutiliza. Cuando el host
proporciona una sesión o un identificador real de despacho, el Principal usa
las operaciones `workflow` junto a las transferencias para registrar el
vínculo y la fase. Si el host no lo proporciona, la captura conserva su estado
parcial y el desarrollo continúa.

## Sesión automática
El CLI toma sesion explícita, --session o CODEX_THREAD_ID en ese orden. start abre el vínculo, checkpoint registra un corte, pause desvincula y resume vuelve a vincular. Al cambiar de hilo desvincular el anterior antes de continuar. Comprobar estado y eventos atribuibles. Sin ID o sin confianza informar captura parcial. No deducir sesiones por hora. Usar finish únicamente al verificar el último PR o cancelar definitivamente. Un run finalizado no admite enlaces nuevos.
