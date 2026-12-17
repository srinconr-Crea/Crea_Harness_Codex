# Distribución manual 0.1.20

La fuente del kit es artifacts/crea-manual-kit-0.1.20/. El motor histórico de src/ tiene su propio ciclo de versiones.
Usa Python 3.13 con requirements-validation.txt del kit y Git disponible. Para ejecutar las pruebas desde un directorio temporal en Windows conviene usar una ruta corta.

1. Ejecuta python -B scripts/validate_manual_0120.py para comprobar la distribución existente sin modificarla.
2. Revisa el diff de la carpeta del kit. Mantén fuera identidad personal, copias de trabajo, configuración activa y evidencias de clientes.
3. Ejecuta python -B scripts/package_manual_0120.py --replace-candidate para recalcular inventario, manifiesto, ZIP, SHA-256 y validación estructural. Sin esa opción se rechaza reemplazar el ZIP.
4. Ejecuta python -B scripts/validate_manual_0120.py --tests para comprobar estructura y ejecutar la suite local sobre el ZIP extraído en un directorio temporal. La ejecución no configura un cliente ni requiere Databricks.

El generador comprueba el ZIP de 0.1.9 y sus archivos de referencia. El sello de tiempo fijo y el orden de entradas facilitan reproducir los bytes con el mismo entorno de compresión.
La validación estructural no certifica neutralidad, operación remota ni ejecución de agentes nativos. Revisa también las referencias documentales y los datos de ejemplo antes de distribuir.

## Adopción

Configura el proyecto con el prompt del kit. El perfil medallón es opcional y contiene convenciones concretas de rutas y jobs. Si el repositorio tiene otra estructura, selecciona sus propias reglas y catálogo. Mantén desactivados los controles que no correspondan a la arquitectura. La publicación separada de producto y setup necesita configuración explícita. Para actualizar un proyecto existente, reconcilia sus políticas y autorizaciones sin copiar el manifiesto como si acreditara el árbol personalizado.
