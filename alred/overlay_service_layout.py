"""Overlay Detail placement shared before XML by the CLI and browser adapter."""
from copy import deepcopy
from dataclasses import replace
import re
import xml.etree.ElementTree as ET

from .render import build_topology_layout, serialize_drawio_layout


def build_overlay_service_detail_layout(context, *, direction,
        detect_node_role_func, get_role_priority_func, is_network_device_type_func):
    layout = build_topology_layout(
        rendered_links=context['rendered_links'], roles=context['roles'],
        normalized_inventory_map=context['normalized_inventory_map'],
        normalized_mgmt_ip_map={}, detect_node_role_func=detect_node_role_func,
        get_role_priority_func=get_role_priority_func,
        is_network_device_type_func=is_network_device_type_func,
        direction=direction, group_by_role=True, group_by_site=True,
        add_comments=False, title=context['title'],
        candidate_links=context['rendered_candidate_links'],
        node_address_lines_map=context['node_address_lines_map'],
        link_label_map=context['link_label_map'], node_role_map=context['node_role_map'],
        node_site_map=context['node_site_map'], sites=context['sites'])
    cells = deepcopy(list(layout.cells))
    placement_roles = set(context['placement_roles'])
    peers = {'inbound', 'outbound', 'service', 'l3vni-interface', 'l2-service', 'service-edge'} | placement_roles

    def center(roles):
        candidates = [c for c in cells if c['kind']=='vertex' and c['value'] in peers | roles]
        target = next((c for c in candidates if c['value'] in roles), None)
        if target is None:
            return
        siblings = [c for c in candidates if c['parent']==target['parent']]
        targets = [c for c in siblings if c['value'] in roles]
        left = min(float(c['x']) for c in siblings)
        right = max(float(c['x'])+float(c['width']) for c in siblings)
        start = min(float(c['x']) for c in targets)
        end = max(float(c['x'])+float(c['width']) for c in targets)
        offset = left+(right-left-(end-start))/2-start
        for c in targets:
            c['x'] = int(float(c['x'])+offset)

    center({'l3vni-interface','l2-service','service-edge'})
    center({'service'})
    center(placement_roles)
    # Match the existing XML policy exactly; never merge differing labels/styles.
    removed = set()
    for container in list(cells):
        if container['kind']!='vertex' or container['value'] not in set(context['vpc_group_roles']):
            continue
        members = {c['id'] for c in cells if c['kind']=='vertex' and c['parent']==container['id']}
        if len(members)<2:
            continue
        groups = {}
        for c in cells:
            if c['kind']=='edge' and not c['value'] and c['source'] in members and c['target']:
                groups.setdefault((c['target'],c['style'],c['parent']),[]).append(c)
        for edges in groups.values():
            if len(edges)==len(members) and {c['source'] for c in edges}==members:
                edges[0]['source'] = container['id']
                removed.update(c['id'] for c in edges[1:])
    return replace(layout, cells=tuple(c for c in cells if c['id'] not in removed))


def serialize_overlay_service_detail(layout, service_id):
    """Page metadata only; placement has already been resolved without XML."""
    root=ET.fromstring('\n'.join(serialize_drawio_layout(layout)))
    page=root.find('diagram')
    if page is None:
        raise ValueError('Overlay Service detail draw.io has no diagram page')
    page.attrib['name']=f'Overlay Detail {service_id}'
    page.attrib['id']=re.sub(r'[^a-z0-9]+','-',f'overlay-detail-{service_id}'.casefold()).strip('-') or 'overlay-detail'
    return ET.tostring(root,encoding='unicode').splitlines()
