<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>
<qgis styleCategories="AllStyleCategories" minScale="1e+08" hasScaleBasedVisibilityFlag="0" version="3.16.9-Hannover" maxScale="0">
  <flags>
    <Identifiable>1</Identifiable>
    <Removable>1</Removable>
    <Searchable>0</Searchable>
  </flags>
  <temporal enabled="0" mode="0" fetchMode="0">
    <fixedRange>
      <start></start>
      <end></end>
    </fixedRange>
  </temporal>
  <customproperties>
    <property key="WMSBackgroundLayer" value="false"/>
    <property key="WMSPublishDataSourceUrl" value="false"/>
    <property key="embeddedWidgets/count" value="0"/>
  </customproperties>
  <pipe>
    <provider>
      <resampling maxOversampling="2" enabled="false" zoomedInResamplingMethod="nearestNeighbour" zoomedOutResamplingMethod="nearestNeighbour"/>
    </provider>
    <rasterrenderer band="1" type="singlebandpseudocolor" nodataColor="" classificationMin="270.5842926" alphaBand="-1" classificationMax="278.6321937" opacity="1">
      <rasterTransparency/>
      <minMaxOrigin>
        <limits>CumulativeCut</limits>
        <extent>CurrentCanvas</extent>
        <statAccuracy>Estimated</statAccuracy>
        <cumulativeCutLower>0.02</cumulativeCutLower>
        <cumulativeCutUpper>0.98</cumulativeCutUpper>
        <stdDevFactor>2</stdDevFactor>
      </minMaxOrigin>
      <rastershader>
        <colorrampshader classificationMode="1" maximumValue="278.63219370000002" clip="0" labelPrecision="4" colorRampType="INTERPOLATED" minimumValue="270.58429260000003">
          <colorramp type="gradient" name="[source]">
            <prop v="60,71,87,255" k="color1"/>
            <prop v="222,79,0,255" k="color2"/>
            <prop v="0" k="discrete"/>
            <prop v="gradient" k="rampType"/>
            <prop v="0.333;118,159,173,255:0.666;255,183,0,255:1;222,79,0,255" k="stops"/>
          </colorramp>
          <item alpha="255" color="#3c4757" label="270.58" value="270.5842925707907"/>
          <item alpha="255" color="#769fad" label="273.26" value="273.26424364401333"/>
          <item alpha="255" color="#ffb700" label="275.94" value="275.94419471723603"/>
          <item alpha="255" color="#de4f00" label="278.63" value="278.63219369157946"/>
          <item alpha="255" color="#de4f00" label="278.63" value="278.63219369157946"/>
        </colorrampshader>
      </rastershader>
    </rasterrenderer>
    <brightnesscontrast gamma="1" contrast="0" brightness="0"/>
    <huesaturation colorizeRed="255" grayscaleMode="0" colorizeGreen="128" colorizeBlue="128" colorizeStrength="100" saturation="0" colorizeOn="0"/>
    <rasterresampler maxOversampling="2"/>
    <resamplingStage>resamplingFilter</resamplingStage>
  </pipe>
  <blendMode>0</blendMode>
</qgis>
