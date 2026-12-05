define("UsrFold_FormPage", /**SCHEMA_DEPS*/[]/**SCHEMA_DEPS*/, function/**SCHEMA_ARGS*/()/**SCHEMA_ARGS*/ {
	return {
		viewConfigDiff: /**SCHEMA_VIEW_CONFIG_DIFF*/[
  {
    "operation": "insert",
    "name": "UsrExtraTab",
    "parentName": "Tabs",
    "propertyName": "items",
    "index": 1,
    "values": {
      "type": "crt.TabContainer",
      "caption": "#ResourceString(UsrExtraTab_caption)#",
      "items": []
    }
  },
  {
    "operation": "insert",
    "name": "UsrAlphaField",
    "parentName": "SideAreaProfileContainer",
    "propertyName": "items",
    "index": 0,
    "values": {
      "type": "crt.Input",
      "label": "#ResourceString(UsrAlphaField_label)#",
      "control": "$UsrAlphaField"
    }
  },
  {
    "operation": "insert",
    "name": "UsrDropField",
    "parentName": "SideAreaProfileContainer",
    "propertyName": "items",
    "index": 1,
    "values": {
      "type": "crt.Input",
      "label": "Drop me",
      "control": "$UsrDropField"
    }
  }
]/**SCHEMA_VIEW_CONFIG_DIFF*/,
		viewModelConfigDiff: /**SCHEMA_VIEW_MODEL_CONFIG_DIFF*/[
  {
    "operation": "merge",
    "path": [
      "attributes"
    ],
    "values": {
      "UsrAlphaField": {
        "modelConfig": {
          "path": "PDS.UsrName"
        }
      },
      "UsrDropField": {
        "modelConfig": {
          "path": "PDS.UsrNotes"
        }
      }
    }
  }
]/**SCHEMA_VIEW_MODEL_CONFIG_DIFF*/,
		modelConfigDiff: /**SCHEMA_MODEL_CONFIG_DIFF*/[
  {
    "operation": "merge",
    "path": [],
    "values": {
      "primaryDataSourceName": "PDS"
    }
  },
  {
    "operation": "merge",
    "path": [
      "dataSources"
    ],
    "values": {
      "PDS": {
        "type": "crt.EntityDataSource",
        "scope": "page",
        "config": {
          "entitySchemaName": "UsrOrder"
        }
      }
    }
  }
]/**SCHEMA_MODEL_CONFIG_DIFF*/,
		handlers: /**SCHEMA_HANDLERS*/[]/**SCHEMA_HANDLERS*/,
		converters: /**SCHEMA_CONVERTERS*/{}/**SCHEMA_CONVERTERS*/,
		validators: /**SCHEMA_VALIDATORS*/{}/**SCHEMA_VALIDATORS*/
	};
});