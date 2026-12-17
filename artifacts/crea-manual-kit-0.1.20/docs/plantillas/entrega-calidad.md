# Entrega a Calidad — <cambio>

Ubicación del expediente de la HU: docs/hu/<cambio>/entrega-calidad.md. Mantener los encabezados.
Completar los campos aplicables y justificar «No aplica». Usar datos sintéticos o referencias autorizadas.

Si se utiliza la publicación por etapas, la validación previa del desarrollador se registra por separado en publication.dev_validation del handoff. Mantener este documento estable durante la pausa. Calidad prueba el SHA integrado tras la fusión.

## Identificación

- HU y enlace:
- Cambio OpenSpec:
- Objetivo y alcance:
- Candidato revisado: enlace al expediente del candidato y al PR cuando exista. Tras la fusión, verificar y registrar el SHA integrado en la rama destino antes de ejecutar.

## Qué cambió

- Componentes y rutas:
- Punto de entrada y parámetros:
- Fuentes, destinos y consumidores:

## Evidencia local

Consultar la vista derivada del handoff de pruebas o revisión para el plan, los
recibos y resultados vigentes. Enlazar el expediente desde esta sección. Registrar
resultados de plataforma aquí después de ejecutarlos. El resultado del gate local
se consulta en su evidencia canónica al preparar el cierre, sin mantener otro
estado manual del gate en esta plantilla.
Indicar por criterio qué cubren los checks y qué queda por probar en plataforma.
Identificar los casos cubiertos con unitarios sintéticos. Si aporta contexto al
traspaso, registrar el resumen informativo de Semgrep o mutación selectiva.

## Requisitos para Calidad

- Ambiente autorizado por Calidad, cómputo y permisos:
- SHA integrado en la rama destino y forma de cargar ese cambio:
- Datos/fixtures, parámetros y objetos aislados:
- Evidencia a conservar y restricciones:

## Escenarios de Calidad

| ID | Criterio | Prioridad | Precondiciones y datos | Pasos | Resultado esperado | Evidencia | Estado |
|---|---|---|---|---|---|---|---|
| QA-01 | <CA> | <prioridad> | <datos> | <pasos> | <resultado> | <ID de corrida/comprobación> | Pendiente de Calidad |

Completar cada campo y mantener «Pendiente de Calidad» mientras el PR esté abierto. Si no hay validación de
plataforma, elimina la fila de ejemplo y escribe una línea con el formato `No aplica: motivo`
en esta sección. Usa casos positivos, negativos y de recuperación cuando correspondan.

## Estado del traspaso

- Estado inicial: Pendiente de Calidad o No aplica con motivo.
- Responsable receptor, cuando se conozca:
- Dependencias y pendientes:
- El líder técnico aprueba y fusiona con la evidencia local vigente.
- Después de fusionar el PR a la rama destino, Calidad verifica y prueba el SHA integrado en Databricks y registra el resultado en el PR de producto antes de Release.
