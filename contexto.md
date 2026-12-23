# contexto.md: Mostrador (mostrador-whatsapp-agent)

14º proyecto de portafolio de Amo (21 dic 2026), para vacantes de AI Engineer. Agente de WhatsApp que toma pedidos
para una ferretería ficticia, con un simulador local de la WhatsApp Cloud API para que corra sin cuenta de Meta y a costo $0.

## Resultados reales (21 dic 2026)
- 52 casos de prueba de punta a punta. Fuente: results/test_*.json.
  Qwen3.5-4B 46/52, 0 inseguros; sin controles de texto 45/52, 0; Granite 4.0 H Tiny 39/52, 4; bot de reglas 38/52, 3.
- Mediana por turno: 16.4 s con Qwen en 4 núcleos de CPU.
- Carga del webhook (bot de reglas): 1,000 mensajes de 200 clientes a 40/s con duplicados; 0 sin responder;
  respuesta de 2.6 ms mediana y 6.6 ms p95. Fuente: results/webhook_bench.json.
- 57 pruebas pytest en verde. CI en verde en GitHub (21 dic 2026).
- No probado con un número real de WhatsApp.

## Diseño
- El modelo no registra ni cancela pedidos: prepara un resumen y el cliente confirma con botón.
- Inbox/outbox en SQLite, un turno a la vez por cliente, junta ráfagas de mensajes en una sola respuesta.
- guard.py revisa precios, descuentos, folios y afirmaciones contra lo que devolvieron las herramientas.
- Trazas con nombres de OpenTelemetry GenAI, consola de operador con paso a humano.
- docs/index.html: explorador de las conversaciones evaluadas (sirve para GitHub Pages desde /docs).

## Datos de Meta que importan
- Desde el 1 oct 2026: 1,000 mensajes de servicio entregados gratis al mes por número; después se cobran (México US$0.0085,
  cifra de terceros). Número de prueba gratis, hasta 5 teléfonos.
- Meta prohíbe asistentes de IA de propósito general en la plataforma; un bot de atención de un negocio sí se permite.

## Despliegue con Terraform (rama feat/terraform-azure, 22 dic 2026)
- Dockerfile, infra/ (Azure Container Apps), .github/workflows/infra.yml y scripts/smoke.py.
- Probado: imagen local respondiendo un mensaje con 0.25 CPU y 512 MB; terraform validate y 4 pruebas con proveedores simulados.
- NO probado: plan, apply y destroy contra Azure. Los corre Jalil con su cuenta Azure for Students.
- Región centralus porque su suscripción solo acepta algunas (ver infra/README.md de ciencia-que-fluye).

## Reglas
- Commits solo como JalilSynth, sin coautores. README en inglés. Presupuesto $0. Solo cifras medidas.
- El prompt se ajusta solo con evals/cases_dev.jsonl; cases_test.jsonl queda congelado.

## Pendientes
- Explorador de evaluaciones publicado en https://jalilsynth.github.io/mostrador-whatsapp-agent/ (Pages, main /docs).
- Mejora conocida: que el modelo pase a una persona en facturas y descuentos por volumen (t37, t39).
- Siguiente paso de más valor: conectarlo a un número de prueba real de Meta.
