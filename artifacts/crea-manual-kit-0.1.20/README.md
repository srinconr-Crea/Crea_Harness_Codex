# Crea Harness para Databricks

Kit local para planificar, implementar y revisar cambios con Codex y OpenSpec. Se entrega sin cliente configurado.

## Preparación

Lee [la guía de instalación](LEEME-CREA.md) y [el prompt inicial](Prompt_configurar-kit-proyecto.txt).
Revisa docs/proyecto.json, registra rutas, ramas y capacidades reales y configura una política de pruebas con criterios verificables. Mantén setup_complete en false hasta validar el entorno y la política.
Con las dependencias de requirements-validation.txt disponibles, ejecuta python -B scripts/crea/validar-kit.py --manifest antes de personalizar y python -B scripts/crea/validar-kit.py después. Para probar el kit usa python -B -m pytest tests/crea.
Conserva configuración personal y secretos fuera de Git. No se necesitan credenciales para la validación estructural.

Consulta [el flujo](docs/flujo-desarrollo.md), [las opciones de arquitectura](docs/perfil-medallon.md) y [la observabilidad](docs/observabilidad.md).

## Actualización del kit

Compara el manifiesto de la versión anterior con el nuevo en una rama local. Reconcilia configuración, políticas y documentos personalizados antes de validar. No reemplaces archivos del cliente en bloque.

## Prompts
- [1. Primera máquina o incorporación de una persona](docs/prompts-desarrollador.md#1-primera-máquina-o-incorporación-de-una-persona)
- [2. Vincular identidad, entorno y captura](docs/prompts-desarrollador.md#2-vincular-identidad-entorno-y-captura)
- [3. Nueva historia en el mismo clon](docs/prompts-desarrollador.md#3-nueva-historia-en-el-mismo-clon)
- [4. Autorizar el desarrollo](docs/prompts-desarrollador.md#4-autorizar-el-desarrollo)
- [5. Publicar solo producto](docs/prompts-desarrollador.md#5-publicar-solo-producto)
- [6. Reanudar en otro chat, día o máquina](docs/prompts-desarrollador.md#6-reanudar-en-otro-chat-día-o-máquina)
- [7. Resultado del desarrollador en Databricks DEV](docs/prompts-desarrollador.md#7-resultado-del-desarrollador-en-databricks-dev)
- [8. Cerrar y entregar setup](docs/prompts-desarrollador.md#8-cerrar-y-entregar-setup)
- [9. Actualizar el harness en un clon configurado](docs/prompts-desarrollador.md#9-actualizar-el-harness-en-un-clon-configurado)
