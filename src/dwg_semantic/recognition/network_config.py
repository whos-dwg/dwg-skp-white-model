"""Source-role configuration for coupled networks, independent of drawing names."""
import math
from copy import deepcopy

from dwg_semantic.recognition.plan_geometry import matches
from dwg_semantic.recognition.rules import STAIR_LAYER_TERMS, nonstructural_layer


def source_role_layers(layers, rules):
    terms={'window':['window','win','窗'], 'door':['door','門','门'],
           'column':['column','col','柱'], 'elevator':['lift','elevator','電梯','电梯'],
           'stair':STAIR_LAYER_TERMS, 'boundary':['beam','balcony','railing','梁','欄杆','栏杆'],
           'railing':['railing','bal','欄杆','栏杆']}
    supplied_terms=rules.get('plan_recognition',{}).get('source_network_layer_terms',{})
    if not isinstance(supplied_terms,dict) or set(supplied_terms)-set(terms):
        raise ValueError('Unknown source-network layer role')
    terms.update(supplied_terms)
    if any(not isinstance(values,list) or any(not isinstance(v,str) or not v.strip() for v in values)
           for values in terms.values()):
        raise ValueError('Source-network layer terms must be lists of nonempty strings')
    return {role+'_layers':[layer for layer in layers if matches(layer,values)]for role,values in terms.items()}


def source_network_config(index, rules, settings, supplied=None):
    layers=sorted(layer for layer in set(index.layers.values()) if not nonstructural_layer(layer, rules))
    semantics=rules.get('layer_semantics',{})
    cfg=source_role_layers(layers,rules)
    cfg['wall_layers']=[layer for layer in layers if matches(layer,semantics.get('architectural_wall',[]))
                        and not matches(layer,semantics.get('wall_finish',[]))]
    cfg['symbol_layers']=[layer for layer in layers if layer in {'0','Layer0'} or layer in cfg['boundary_layers']]
    cfg['perimeter_support_layers']=[layer for layer in layers if layer in {'0','Layer0'}]
    cfg.update(maximum_collinear_gap_mm=settings['collinear_gap_repair_mm'],
        minimum_repair_source_length_mm=settings['collinear_gap_minimum_source_length_mm'],
        maximum_material_inradius_mm=settings['maximum_wall_inradius_mm'],
        maximum_material_hydraulic_width_mm=settings['maximum_wall_hydraulic_width_mm'],
        minimum_paired_width_mm=rules.get('geometry',{}).get('parallel_wall_spacing_min_mm',40),
        maximum_paired_width_mm=rules.get('geometry',{}).get('parallel_wall_spacing_max_mm',450),
        minimum_paired_length_mm=20, minimum_opening_span_mm=300, maximum_leaf_span_mm=3000,
        host_search_mm=settings['door_host_search_mm'], maximum_axis_alignment_degrees=2,
        maximum_opening_component_extent_mm=settings.get('maximum_opening_component_extent_mm',
            rules.get('opening',{}).get('maximum_component_extent_mm',12000)),
        host_face_alignment_tolerance_mm=max(.1,index.precision*2),
        frame_recess_mm=settings['maximum_frame_recess_mm'], assembly_connection_mm=settings['door_assembly_connection_mm'],
        frame_connection_mm=25, minimum_region_area_mm2=settings['minimum_material_area_mm2'],
        minimum_diagonal_projection_mm=20, minimum_stair_mark_length_mm=100,
        stair_mark_membership_mm=settings['stair_mark_boundary_tolerance_mm'],
        minimum_cross_inside_ratio=.7, cross_endpoint_membership_mm=settings['symbol_boundary_search_mm'])
    cfg['opening_host_alignment_overrides']={}
    if supplied:
        if not isinstance(supplied,dict) or set(supplied)-set(cfg):
            raise ValueError('Unknown source-network configuration field')
        # Recognition canonicalizes its published config. It must own those
        # nested lists/dicts: changing caller decisions on a cache miss makes
        # prepare and independent replay bind different input digests.
        cfg.update(deepcopy(supplied))
    for key,value in cfg.items():
        if key=='opening_host_alignment_overrides':
            if not isinstance(value,dict) or any(not isinstance(identity,str) or not isinstance(row,dict)
                or not {'tolerance_mm','reason'}<=set(row) or set(row)-{'tolerance_mm','reason','native_endcap_throat'} or not isinstance(row['reason'],str) or not row['reason'].strip()
                or isinstance(row['tolerance_mm'],bool) or not isinstance(row['tolerance_mm'],(int,float))
                or not math.isfinite(row['tolerance_mm']) or row['tolerance_mm']<=0 for identity,row in value.items()):
                raise ValueError('Opening host overrides require exact candidate IDs, finite tolerances and reasons')
        elif key.endswith('_layers'):
            if not isinstance(value,list) or any(not isinstance(v,str) or v not in layers for v in value):
                raise ValueError('Source-network roles must name actual source layers: '+key)
            cfg[key]=sorted(set(value))
        elif isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<0:
            raise ValueError('Source-network geometry settings must be finite and nonnegative: '+key)
    if not cfg['wall_layers']:
        raise ValueError('Coupled wall networks require source wall roles')
    if not 0<cfg['minimum_cross_inside_ratio']<=1:
        raise ValueError('Cross-mark membership ratio must be between zero and one')
    if cfg['minimum_paired_width_mm']<=0 or cfg['maximum_paired_width_mm']<cfg['minimum_paired_width_mm']:
        raise ValueError('Invalid measured wall-width interval')
    zero_allowed={'maximum_collinear_gap_mm','minimum_repair_source_length_mm','stair_mark_membership_mm'}
    if any(value<=0 for key,value in cfg.items() if not key.endswith('_layers') and key not in zero_allowed and key!='opening_host_alignment_overrides'):
        raise ValueError('Source-network geometry tolerances must be positive')
    if cfg['maximum_leaf_span_mm']<cfg['minimum_opening_span_mm'] or cfg['maximum_axis_alignment_degrees']>=90:
        raise ValueError('Invalid measured opening interval or alignment angle')
    return cfg
