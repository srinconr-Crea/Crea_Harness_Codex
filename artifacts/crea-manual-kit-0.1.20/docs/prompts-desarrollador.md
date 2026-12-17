# Prompts de desarrollo

## 1. Primera máquina o incorporación de una persona

> Usa $crea-preparar-desarrollador para inspeccionar el clon, upstream, herramientas y autor Git. Solicita permiso antes de instalar o vincular datos personales.

## 2. Vincular identidad, entorno y captura

> Confirma mi intérprete, perfil, host y la identidad esperada en CREA_EXPECTED_DATABRICKS_USER antes de una lectura autorizada. No expongas secretos.

## 3. Nueva historia en el mismo clon

> Usa $crea-orquestador con mi historia y criterios. Comprueba limpieza, origen y destino. Solo si autoricé actualizar una base compatible usa git pull --ff-only. Presenta el plan de Planner y espera.

## 4. Autorizar el desarrollo

> Autorizo Apply del plan presentado. Continúa con Tester y Reviewer usando pruebas locales. Detente antes del cierre.

## 5. Publicar solo producto

> Presenta el candidato de producto, el destino delivery.pr_target_branch o project.base_branch y la evidencia. Pausa para solicitar las autorizaciones de cierre y publicación.

## 6. Reanudar en otro chat, día o máquina

> Reanuda desde los artefactos y el SHA comprobado. Conserva aprobaciones vigentes y señala cambios que invaliden evidencia.

## 7. Resultado del desarrollador en Databricks DEV

> Registra el resultado humano del entorno elegido (por ejemplo DEV) con SHA y escenarios. Distingue Pasaron, Fallaron y pendientes. No ejecutes acciones remotas.

## 8. Cerrar y entregar setup

> Si se habilitó entrega separada, muestra el diff de setup y delivery.setup_branch. Solicita aprobación de Sync, Archive y de cada acción Git.

## 9. Actualizar el harness en un clon configurado

> Solo con entrega separada, revisa delivery.setup_branch y la configuración personal. Explica el resultado de actualizar_harness.py y solicita autorización antes de --prepare. Para rama única consulta la guía de actualización del kit.
