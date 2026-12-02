"""Shared generation settings; legacy projects keep their original layout."""
import math

PRESETS = {'portrait': (1080,1920), 'landscape': (1920,1080), 'square': (1080,1080), 'reference': (720,1280)}
DISPLAY_KEYS = ('format','width','height','layout_style','media_fit','show_sources','show_disclosure','minimal_text')

def image_heading_geometry(width,height):
    """One compact heading row outside an ordinary still image's source pixels.

    The browser's imageHeadingGeometry mirrors these integer metrics and has a
    cross-runtime regression; no content-dependent guessed blank areas are used.
    """
    unit=min(width,height)
    top=int(height*.025);size=int(unit*.040)
    outline=max(2,round(unit*.004))
    bottom=top+math.ceil(size*1.35)+2*outline+max(6,math.ceil(unit*.015))
    bottom+=bottom%2  # YUV420 padding otherwise rounds an odd origin down.
    return {'top':top,'size':size,'bottom':bottom}

def dimensions(data):
    kind=data.get('format','portrait')
    if kind in PRESETS:return PRESETS[kind]
    if kind!='custom':raise ValueError('不支持此画幅')
    width,height=data.get('width'),data.get('height')
    validate_dimensions(width,height)
    return width,height

def effective_display_settings(data):
    """Describe the renderer's active canvas without overwriting saved inputs.

    Width/height fields remain editable custom-size memory when a preset is
    selected. Only the settings copy sent to planning/review uses preset pixels.
    """
    settings={key:data[key] for key in DISPLAY_KEYS if key in data}
    settings.setdefault('format','portrait')
    settings['width'],settings['height']=dimensions(data)
    settings.setdefault('minimal_text',False)
    return settings

def validate_dimensions(width,height):
    if any(type(n) is not int or not 320<=n<=3840 or n%2 for n in (width,height)):
        raise ValueError('宽高须为 320～3840 之间的偶数像素')
    if width*height>8294400:raise ValueError('总像素不能超过 8294400（4K）')
    if max(width/height,height/width)>3:raise ValueError('画幅长宽比例不能超过 3:1')

def validate_display(data):
    dimensions(data)
    if data.get('layout_style','editorial') not in ('editorial','immersive'):raise ValueError('不支持此布局')
    if data.get('media_fit','contain') not in ('contain','cover'):raise ValueError('不支持此素材显示方式')
    for key in ('show_sources','show_disclosure','minimal_text'):
        if key in data and type(data[key]) is not bool:raise ValueError('画面标注开关必须是布尔值')
