"""Windowed thermal processing. The input is always read-only."""
import json
import math
import sys
from contextlib import ExitStack
import numpy as np
import rasterio
from rasterio.features import geometry_mask
from rasterio.windows import Window
import torch
import torch.nn.functional as F


def local(x, valid, method, strength):
    # Subtract a local origin before computing variance to retain small differences.
    origin = x[valid].mean()
    z = torch.where(valid, x-origin, 0.)
    mask = valid.float()
    if method == "median":
        patches = F.pad(x, (1,)*4, value=float("nan")).unfold(0,3,1).unfold(1,3,1)
        med = patches.flatten(2).nanmedian(-1).values
        return med
    # Guided filter: a 5 x 5 window (radius 2) and a regularisation of (3 sigma)^2, i.e. detail whose
    # local spread is below about 3x the stated noise is treated as noise and smoothed, while
    # stronger structure (edges, hot spots) is kept. Measured on a real Landsat scene with added
    # noise this beats a 3 x 3 median at sigma 1 K on both error and edge fidelity (tests/test_thermal_quality.py).
    radius = 2 if method == "guided" else 15

    def box(t):
        return F.avg_pool2d(t[None,None], 2*radius+1, 1, radius)[0,0]

    weight = box(mask).clamp_min(1e-10)
    mean = box(z)/weight
    var = (box(z*z)/weight-mean.square()).clamp_min(0)
    if method == "guided":
        a = var/(var + (3.0*strength)**2)
        return origin + (box(a*mask)*z + box((1-a)*mean*mask))/weight
    return .5 + .5*torch.tanh(strength*(z-mean)/(2*torch.sqrt(var+1e-8)))


def clahe(x, valid, strength):
    # Windows start on a 64-pixel grid. Interpolate four neighbouring CDFs.
    h,w = x.shape
    rows, cols = (h+63)//64, (w+63)//64
    y,i = torch.meshgrid(torch.arange(h,device=x.device), torch.arange(w,device=x.device), indexing="ij")
    b = (x.nan_to_num().clamp(0,1)*255).round().long()
    indices = ((y//64)*cols+i//64)*256+b
    hist = torch.zeros(rows*cols*256, device=x.device)
    hist.scatter_add_(0, indices.flatten(), valid.float().flatten())
    hist = hist.view(rows,cols,256)
    n = hist.sum(2,keepdim=True)
    clipped = torch.minimum(hist, (strength*n/256).clamp_min(1))
    cdf = (clipped+(n-clipped.sum(2,keepdim=True))/256).cumsum(2)/n.clamp_min(1)
    cdf = torch.where(n>0,cdf,torch.arange(256,device=x.device)/255.)
    def axis(v, size):
        v = ((v+.5)/64-.5).clamp(0,size-1)
        return v.long(), (v.long()+1).clamp_max(size-1), v-v.floor()
    l,r,u = axis(i,cols)
    t,d,v = axis(y,rows)
    return torch.lerp(torch.lerp(cdf[t,l,b],cdf[t,r,b],u),
                      torch.lerp(cdf[d,l,b],cdf[d,r,b],u),v)


def run(o):
    method = o["method"]
    device = "cuda" if o["device"] == "cuda" and torch.cuda.is_available() else "cpu"
    strength = o.get("strength",1.)
    display = method == "local"
    unit = "index" if display else o.get("unit","")
    with ExitStack() as stack:
        src = stack.enter_context(rasterio.open(o["input"]))
        if src.count != 1:
            raise ValueError("Select one thermal band.")
        qa = stack.enter_context(rasterio.open(o["qa"])) if o.get("qa") else None
        if qa and (qa.shape,qa.transform,qa.crs) != (src.shape,src.transform,src.crs):
            raise ValueError("Quality layer must match the original temperature grid.")
        if method in ("landsat","modis","eco") and not np.issubdtype(src.dtypes[0],np.integer):
            raise ValueError("Packed product requires original integer DN. For decoded LST select Kelvin.")
        if method == "aoi" and (src.tags().get("TIPS_KIND") in ("LST","display") or
                                not 0 < o["epsilon"] <= 1 or o["wave"] <= 0):
            raise ValueError("Use brightness temperature and check emissivity and wavelength.")
        if src.tags().get("TIPS_KIND") == "display" and not display:
            raise ValueError("Select a quantitative input instead of a display index.")
        unit = unit or src.units[0] or ""
        dst = stack.enter_context(rasterio.open(o["output"],"w",driver="GTiff",count=1,
            width=src.width,height=src.height,transform=src.transform,crs=src.crs,
            dtype="float32",nodata=np.nan,tiled=True,compress="deflate",predictor=3,BIGTIFF="IF_SAFER"))
        if unit:
            dst.set_band_unit(1,unit)
        kind = "display" if display else (src.tags().get("TIPS_KIND","filtered") if method in ("guided","median") else "LST")
        dst.update_tags(TIPS_KIND=kind, TIPS_METHOD=method, TIPS_PARAMETERS=json.dumps(
            {k:v for k,v in o.items() if k not in ("geometry","output")}))
        windows = [Window(x,y,min(512,src.width-x),min(512,src.height-y))
                   for y in range(0,src.height,512) for x in range(0,src.width,512)]
        halo = {"guided":6,"median":1,"local":15,"clahe":64}.get(method,0)
        count = 0
        for j,w in enumerate(windows):
            ext = Window(w.col_off-halo,w.row_off-halo,w.width+2*halo,w.height+2*halo).intersection(
                Window(0,0,src.width,src.height))
            raw = src.read(1,window=ext,masked=True).astype("float64").filled(np.nan)
            if qa:
                q = qa.read(1,window=w,masked=True)
                raw[np.ma.getmaskarray(q) | ((q.data.astype("int64") & (63 if method=="landsat" else 3)) != 0)] = np.nan
            if method == "aoi":
                outside = geometry_mask([o["geometry"]],raw.shape,src.window_transform(w))
                raw[outside] = np.nan
            x = torch.as_tensor(raw,device=device)
            if method in ("landsat","modis","eco","packed"):
                scale,offset,low,high = {"landsat":(.00341802,149.,1,65535),
                    "modis":(.02,0.,7500,65535),"eco":(.02,0.,1,65535),
                    "packed":(o.get("scale"),o.get("offset"),o.get("low"),o.get("high"))}[method]
                x = torch.where((x>=low)&(x<=high),x*scale+offset,float("nan"))
            else:
                x = x*src.scales[0]+src.offsets[0]
            valid = torch.isfinite(x)
            x[~valid] = float("nan")
            if valid.any():
                if method == "clahe":
                    lo,hi = o["range"]
                    if hi <= lo:
                        raise ValueError("Constant input has no contrast.")
                    # Equalise locally, then return to the source unit and blend half-and-half
                    # with the original, so values stay inside the original range and near
                    # the original while local contrast improves.
                    orig = x.float()
                    eq = clahe(((orig-lo)/(hi-lo)).float(),valid,strength)
                    x = orig + 0.5*((lo+eq*(hi-lo))-orig)
                elif method in ("guided","median","local"):
                    x = local(x.float(),valid,method,strength)
                else:
                    if method == "aoi":
                        if o["input_unit"] == "C":
                            x += 273.15
                        if (x[valid] < 100).any() or (x[valid] > 2000).any():
                            raise ValueError("Check input units and NoData. Expected 100–2000 K.")
                        # Invert monochromatic Planck radiance B(Tb)/epsilon.
                        c = 14387.76877/o["wave"]
                        x = c/torch.log1p(o["epsilon"]*torch.expm1(c/x))
                    elif (x[valid] < 100).any() or (x[valid] > 2000).any():
                        raise ValueError("Check temperature product, valid DN limits and scaling.")
                    if unit == "C":
                        x -= 273.15
            x[~valid] = float("nan")
            a,b = w.row_off-ext.row_off,w.col_off-ext.col_off
            out = x[a:a+w.height,b:b+w.width].float().cpu().numpy()
            count += int(np.isfinite(out).sum())
            dst.write(out,1,window=w)
            if j == 0 or 100*j//len(windows) != 100*(j+1)//len(windows):
                print(100*(j+1)//len(windows),flush=True)
        if not count:
            raise ValueError("No valid pixels. Check AOI overlap, product and quality flags.")
    return dict(device=device, count=count, unit=unit)


if __name__ == "__main__":
    with open(sys.argv[1]) as f:
        print(json.dumps(run(json.load(f))))
