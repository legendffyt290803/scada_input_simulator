/**
 * Browser conversion work-in-progress. Pure planning functions only.
 * Not a replacement for scada.py: no Modbus server, webhooks, ACK register,
 * real task execution, persistent deduplication or type-3 handover.
 * Never treat a plan as a DFleet ACK or proof that a task was created.
 */
const NAMES = ['command_id','command_type','src_l','src_x','src_y','src_z','dst_l','dst_x','dst_y','dst_z','amr_id'];
const OCR = new Set([11,12,13,10011,10012]);
const FLOORS = Object.freeze({1:0,2:0,3:1,4:1});
const DEFAULTS = Object.freeze({
  unloading_to_staging:'1A Unloading To Staging', ground_floor:'1B Pick And Place GF',
  first_floor:'1C Pick And Place 1F', ocr_ground:'2A Staging To OCR GF', ocr_first:'2B Staging To OCR 1F'
});
export function planCommand(values, config) {
  if (!Array.isArray(values) || values.length !== 11 || values.some(v => !Number.isInteger(v) || v < 0 || v > 65535))
    throw new TypeError('Exactly 11 unsigned 16-bit integers are required.');
  const c=Object.fromEntries(NAMES.map((name,i)=>[name,values[i]]));
  if (!c.command_id) throw new RangeError('Command ID must be non-zero.');
  if (![1,2,3].includes(c.command_type)) return {status:'rejected', reason:'unknown_command_type'};
  // Type 3 changes live task state and requires the converter's stateful handover.
  if (c.command_type===3) return {status:'unsupported',reason:'type_3_handover_requires_verified_state'};
  if (!config || !config.locationMap || !config.amrUuids) throw new TypeError('Explicit test location map and AMR mappings are required.');
  const src=config.locationMap[String(c.src_l)], dst=config.locationMap[String(c.dst_l)];
  if (src == null || dst == null || (c.command_type===2 && !OCR.has(c.dst_l))) return {status:'rejected',reason:'unknown_location'};
  const sf=c.src_l>=10000, df=c.dst_l>=10000;
  if (sf!==df) return {status:'rejected',reason:'different_floors'};
  if (c.amr_id!==0 && (!Object.hasOwn(FLOORS,c.amr_id) || !config.amrUuids[c.amr_id] || Boolean(FLOORS[c.amr_id])!==sf))
    return {status:'rejected',reason:'amr_not_allowed'};
  let key=c.command_type===1 ? ([31,32].includes(c.src_l)?'unloading_to_staging':sf?'first_floor':'ground_floor') : sf?'ocr_first':'ocr_ground';
  let template=(config.templates || {})[key] ?? DEFAULTS[key];
  if (typeof template !== 'string' || !template.trim()) throw new TypeError('A non-empty template name is required.');
  const params={'Pickup Station':src,'Pickup L':c.src_l,'Pickup X':c.src_x,'Pickup Y':c.src_y,'Pickup Z':c.src_z,'Drop Station':dst,'Drop L':c.dst_l,'Drop X':c.dst_x,'Drop Y':c.dst_y,'Drop Z':c.dst_z,'Command ID':c.command_id};
  const request={task_template:template,params:JSON.stringify(params),name:`${c.command_id} ${template}`};
  if (c.amr_id!==0) request.agv_id=config.amrUuids[c.amr_id];
  return {status:'planned',request};
}
/** Mock-only dispatch: no HTTP, writes, live credentials, or real AGVs. */
export function dispatchToFake(plan, fake) {
  if (plan.status !== 'planned') return {status:'not_dispatched',reason:plan.reason};
  if (!fake || fake.kind !== 'local-fake-only' || !Array.isArray(fake.tasks)) throw new TypeError('A local fake is required.');
  const existing=fake.tasks.find(t=>t.name===plan.request.name);
  if (existing) return {status:'already_in_fake',task:existing};
  const task=structuredClone(plan.request); fake.tasks.push(task);
  return {status:'created_in_fake',task};
}
