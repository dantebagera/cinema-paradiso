import Button from '../../components/ui/Button.jsx';
import FormField, { Select, Input } from '../../components/ui/FormField.jsx';
import SettingsPanel from '../../components/ui/SettingsPanel.jsx';
import { SlidersHorizontal } from 'lucide-react';
import { useEffect, useState } from 'react';
import { fetchJson } from '../../api/client.js';

export default function AcquisitionProfiles({ notify }) {
  const [data, setData] = useState(null), [profile, setProfile] = useState(null), [error, setError] = useState(''), [makeDefault, setMakeDefault] = useState(false);
  async function load() { try { const result = await fetchJson('/api/acquisition/profiles'); setData(result); setProfile(result.profiles.find((row) => row.id === result.movie_default)); } catch (e) { setError(e.message); } }
  useEffect(() => { load(); }, []);
  async function save() { try { await fetchJson('/api/acquisition/profiles', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ profile, make_default: makeDefault }) }); notify('Quality profile saved', 'success'); await load(); } catch (e) { setError(e.message); } }
  return <SettingsPanel aria-label="Quality Profiles" icon={SlidersHorizontal} title="Quality Profiles" label="Downloads"
    text="Source and resolution are separate choices. Existing movie selection remains on its compatibility policy during shadow comparison. Local files stay visible and playable."
    feedback={error && <p role="alert">{error}</p>}>
    {data && profile && <><FormField label="Profile"><Select value={profile.id} onChange={(e) => setProfile(data.profiles.find((row) => row.id === e.target.value))}>{data.profiles.map((row) => <option key={row.id} value={row.id}>{row.name}</option>)}</Select></FormField>
      <Button onClick={() => setProfile({ ...structuredClone(profile), id: `profile-${Date.now()}`, name: 'New profile' })}>Duplicate profile</Button>
      <FormField label="Name"><Input value={profile.name} onChange={(e) => setProfile({ ...profile, name: e.target.value })} /></FormField>
      <FormField label="Cutoff"><Select value={profile.cutoff} onChange={(e) => setProfile({ ...profile, cutoff: e.target.value })}>{data.resolutions.map((value) => <option key={value}>{value}</option>)}</Select></FormField>
      <label className="settings-checkbox-field"><input type="checkbox" checked={profile.automatic_upgrades} onChange={(e) => setProfile({ ...profile, automatic_upgrades: e.target.checked })} /><span><strong>Allow automatic upgrades</strong></span></label>
      <details className="settings-policy-table"><summary>Source and resolution policy</summary><table className="quality-profile-table"><thead><tr><th>Source</th>{data.resolutions.map((value) => <th key={value}>{value}</th>)}</tr></thead><tbody>{data.sources.map((source) => <tr key={source.id}><th>{source.label}<small> · {source.family}</small></th>{data.resolutions.map((resolution) => { const key = `${source.id}:${resolution}`; return <td key={key}><Select aria-label={`${source.label} ${resolution}`} value={profile.states[key]} onChange={(e) => setProfile({ ...profile, states: { ...profile.states, [key]: e.target.value } })}>{data.states.map((state) => <option key={state} value={state}>{state.replaceAll('_', ' ')}</option>)}</Select></td>; })}</tr>)}</tbody></table></details>
      <div className="settings-two-column">{[['minimum_bytes','Minimum bytes'],['maximum_bytes','Maximum bytes (0 = unlimited)'],['minimum_seeders','Minimum seeders'],['minimum_score','Minimum format score'],['delay_seconds','Search delay in seconds']].map(([key,label]) => <FormField key={key} label={label}><Input type="number" min="0" value={profile[key]} onChange={(e) => setProfile({ ...profile, [key]: Number(e.target.value) })} /></FormField>)}</div>
      <label className="settings-checkbox-field"><input type="checkbox" checked={makeDefault} onChange={(e)=>setMakeDefault(e.target.checked)} /><span><strong>Use as movie default for shadow decisions</strong></span></label>
      <FormField label="Import policy"><Select value={profile.import_mode} onChange={(e)=>setProfile({...profile,import_mode:e.target.value})}><option value="move">Existing movie move policy</option><option value="hardlink_copy">Keep seeding: hardlink, copy if needed</option><option value="copy">Keep seeding: copy</option></Select></FormField>
      <FormField label="Seeding cleanup"><Select value={profile.seeding_mode} onChange={(e)=>setProfile({...profile,seeding_mode:e.target.value})}><option value="none">Stop after verified import</option><option value="forever">Keep seeding</option><option value="ratio">After ratio</option><option value="time">After time</option><option value="ratio_or_time">After ratio or time</option><option value="ratio_and_time">After ratio and time</option></Select></FormField>
      <div className="settings-two-column"><FormField label="Seed ratio"><Input type="number" min="0" step="0.1" value={profile.seed_ratio} onChange={(e)=>setProfile({...profile,seed_ratio:Number(e.target.value)})}/></FormField><FormField label="Seed time in seconds"><Input type="number" min="0" value={profile.seed_time_seconds} onChange={(e)=>setProfile({...profile,seed_time_seconds:Number(e.target.value)})}/></FormField><FormField label="Maximum retries"><Input type="number" min="0" max="20" value={profile.retry_max_attempts} onChange={(e)=>setProfile({...profile,retry_max_attempts:Number(e.target.value)})}/></FormField><FormField label="Retry backoff in seconds"><Input type="number" min="0" value={profile.retry_backoff_seconds} onChange={(e)=>setProfile({...profile,retry_backoff_seconds:Number(e.target.value)})}/></FormField></div>
      <details><summary>Custom format scores ({profile.formats.length})</summary>{profile.formats.map((rule,index)=><div className="settings-two-column" key={index}>
        <Select aria-label={`Format ${index+1} field`} value={rule.field} onChange={(e)=>setProfile({...profile,formats:profile.formats.map((r,i)=>i===index?{...r,field:e.target.value}:r)})}>{['source','resolution','codec','hdr','group','edition','title','language','audio'].map((field)=><option key={field}>{field}</option>)}</Select>
        <Input aria-label={`Format ${index+1} value`} value={rule.value} onChange={(e)=>setProfile({...profile,formats:profile.formats.map((r,i)=>i===index?{...r,value:e.target.value}:r)})}/>
        <Input aria-label={`Format ${index+1} score`} type="number" value={rule.score} onChange={(e)=>setProfile({...profile,formats:profile.formats.map((r,i)=>i===index?{...r,score:Number(e.target.value)}:r)})}/>
        <Button onClick={()=>setProfile({...profile,formats:profile.formats.filter((_,i)=>i!==index)})}>Remove format</Button>
      </div>)}<Button disabled={profile.formats.length>=30} onClick={()=>setProfile({...profile,formats:[...profile.formats,{field:'codec',op:'contains',value:'HEVC',score:10}]})}>Add format rule</Button></details>
      <Button variant="primary"  onClick={save}>Save quality profile</Button>
    </>}
  </SettingsPanel>;
}
