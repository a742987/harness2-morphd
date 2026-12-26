const iconUrl = new URL("../favicon.svg", import.meta.url).href;

export function BrandMark() {
  return <img className="brand-mark" src={iconUrl} alt="" />;
}
