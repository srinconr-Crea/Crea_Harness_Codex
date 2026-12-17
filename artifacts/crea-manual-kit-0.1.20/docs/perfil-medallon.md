# Perfil opcional de arquitectura medallón

La instalación base usa el inventario y la política del proyecto. Para un repositorio SQL, por ejemplo, registra sus directorios y checks locales sin habilitar el perfil. Para cualquier arquitectura documenta contratos por capa y activa únicamente constituciones revisadas.

El perfil de referencia de scripts/crea/testing/medallion.py exige notebooks_databricks/business_layer/bi_*/ con silver_raw, silver_business, shared y gold, dimensiones en conformed/conf_dim y jobs JSON en jobs_databricks/. El generador job_medallion.py ejemplifica una tarea Silver. No actives estas convenciones si el árbol difiere.

Para adoptar este perfil revisa ROLES, la plantilla de job, el catálogo y los tests test_medallion_*. Configura validation.medallion_architecture y medallion_local_validation_matrix con el contrato de docs/plantillas/validaciones-locales.schema.json y checks reales en la política. medallion_closure_controls añade evidencia de reglas, contexto y cierre. La entrega separada medallion_split_delivery requiere delivery.setup_branch y delivery.publish_approval igual a product_then_dev_then_setup. El actualizador de ramas solo aplica a esa modalidad.

local_tests_with_quality_handoff restringe los checks a pytest local y exige un traspaso a Calidad. Revisa los escenarios contra el SHA integrado en el destino elegido. Las opciones se entregan desactivadas y no conceden acceso remoto.


Las plantillas policy-medallion.example.json y execution-medallion.example.json de docs/plantillas son ejemplos inactivos. Revisa rutas y criterios, configura los checks del proyecto y establece la huella de la política revisada en la configuración de ejecución. Nunca uses el ejemplo como evidencia de pruebas.
